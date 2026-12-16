"""The single error boundary every MCP tool runs inside (spec: tools/error-boundary).

Tools contain business logic only. They:

* parse input with :func:`normalize_input` (raises :class:`InvalidInputError`),
* check adapter results with :func:`require_success` (raises
  :class:`ToolOperationError`), and
* return their success payload.

:func:`tool_boundary` turns anything raised into the uniform error payload -
``status``, ``message``, ``error_type``, ``hint`` and ``execution_time`` (the
adapter's timing, else the tool's own wall time) - using :class:`ErrorClassifier` to name the failure.
A successful reply also gets ``server_time_s``, the whole call's time in the
server (``execution_time`` is the tool's own, often one COM call). Each call
logs one line saying where that time went (``CallTiming`` in
``adapters/pywin32_adapter.py``), and with ``SOLIDWORKS_MCP_TIMING=1`` every
reply carries the same breakdown as ``timing``. A tool may send MCP content
beside its reply (:func:`with_content`, e.g. a picture); the reply is still
the structured content.
:class:`ToolRegistrar` applies the boundary to every tool at registration, so no
tool can forget it. It also adds each tool's support level (from
``support_levels.py``) to its tags and, for a beta or experimental tool, a
``warning`` to its successful results. Given the adapter, it gives every tool
that acts on a document a ``document`` argument (``target_document.py``),
makes that document the active one before the tool runs, and adds a warning
when another MCP server is working on the same document.
"""

from __future__ import annotations

import functools
import inspect
import os
import time
import types
import typing
from collections.abc import Awaitable, Callable, Collection, Mapping
from typing import Annotated, Any, cast

from fastmcp.tools import ToolResult
from fastmcp.utilities.docstring_parsing import parse_docstring
from loguru import logger
from pydantic import BaseModel, Field, ValidationError

from ..adapters.base import AdapterResult
from ..adapters.pywin32_adapter import CallTiming, timed_call
from .error_classifier import (
    INTERNAL,
    INVALID_INPUT,
    NOT_SUPPORTED,
    NOT_SUPPORTED_HINT,
    Classification,
    ErrorClassifier,
)
from .input_compat import removed_inputs
from .support_levels import SUPPORT_LEVELS, Support
from .target_document import DOCUMENT_DESCRIPTION, takes_document
from .tool_groups import group_for, group_tag
from .tool_hints import TOOL_HINTS, ToolHints

_INVALID_INPUT_HINT = (
    "Fix the named field(s) and call the tool again; see the tool's input "
    "schema for the expected types and units."
)
_CLASSIFIER = ErrorClassifier()


class InvalidInputError(ValueError):
    """The tool's input failed validation; the adapter was not called."""


class ToolOperationError(Exception):
    """An adapter operation reported failure.

    Attributes:
        execution_time: The adapter's timing for the failed call, if any.
        data: Diagnostic data that explains the failure (e.g. rebuild errors),
            returned to the caller under ``data``.
        classification: The ``error_type`` and ``hint`` to report, when the
            raiser already knows them (``execute_workflow`` passing on its
            failed step's); otherwise the classifier names the failure.
    """

    def __init__(
        self,
        message: str,
        execution_time: float | None = None,
        data: Any = None,
        classification: Classification | None = None,
    ) -> None:
        super().__init__(message)
        self.execution_time = execution_time
        self.data = data
        self.classification = classification


class UnsupportedOperationError(Exception):
    """The active adapter has no capability for the requested operation."""


def require_capability(adapter: Any, method: str, message: str) -> None:
    """Raise :class:`UnsupportedOperationError` unless ``adapter`` has ``method``.

    Args:
        adapter: The active SolidWorks adapter.
        method: The adapter method the tool needs.
        message: What was not done, and what to do instead.
    """
    if not hasattr(adapter, method):
        raise UnsupportedOperationError(message)


def normalize_input[TModel: BaseModel](
    input_data: Any, model_type: type[TModel]
) -> TModel:
    """Validate ``input_data`` as ``model_type``.

    Args:
        input_data: A ``model_type`` instance, a mapping of its fields, another
            pydantic model (converted through ``model_dump``), or ``None`` for
            a tool whose fields all have defaults.
        model_type: The tool's pydantic input model.

    Returns:
        TModel: The validated model.

    Raises:
        InvalidInputError: Naming the offending field(s).
    """
    if isinstance(input_data, model_type):
        return input_data
    if input_data is None:
        input_data = {}
    elif not isinstance(input_data, dict) and hasattr(input_data, "model_dump"):
        input_data = input_data.model_dump()
    try:
        return model_type.model_validate(input_data)
    except ValidationError as exc:  # also wraps ValueErrors from validators
        raise InvalidInputError(describe_validation_error(exc)) from exc


def describe_validation_error(exc: ValidationError) -> str:
    """Render a pydantic error as ``field: problem; field: problem``."""
    return _describe_errors(exc.errors())


def _describe_errors(errors: Collection[Any]) -> str:
    """Render pydantic error entries as ``field: problem; field: problem``."""
    parts = []
    for error in errors:
        field = ".".join(str(p) for p in error.get("loc", ())) or "input"
        parts.append(f"{field}: {error.get('msg', 'invalid')}")
    return "; ".join(parts)


def input_model(fn: Callable[..., Any]) -> type[BaseModel] | None:
    """The input model of a tool's first parameter, where a call's input dict goes.

    Args:
        fn: The tool function, inside its boundary or not.

    Returns:
        type[BaseModel] | None: The model; None for a tool that takes no
        input or takes a plain mapping.
    """
    first = next(
        (
            p.name
            for p in inspect.signature(fn).parameters.values()
            if p.kind is not inspect.Parameter.KEYWORD_ONLY
        ),
        None,
    )
    return None if first is None else model_parameters(fn).get(first)


def input_problems(
    model: type[BaseModel], arguments: dict[str, Any], unknown: Collection[str] = ()
) -> str | None:
    """What the boundary would refuse in ``arguments``, found without running the tool.

    ``arguments`` are validated as ``model``, as the boundary validates a
    tool's input dict, and checked for removed inputs. The fields named in
    ``unknown`` hold values known only when the tool runs (a workflow's
    ``$steps`` references): they are left out, and so is any error about
    them or about the input as a whole, which their values might answer.

    Args:
        model: The tool's input model (:func:`input_model`).
        arguments: The tool's fields.
        unknown: Top-level fields whose values aren't known yet.

    Returns:
        str | None: The problems, as ``field: problem; field: problem``, or
        None when the boundary would take the input.
    """
    known = {key: value for key, value in arguments.items() if key not in unknown}
    try:
        validated = model.model_validate(known)
    except ValidationError as exc:
        errors = [
            error
            for error in exc.errors()
            if not unknown or (error["loc"] and error["loc"][0] not in unknown)
        ]
        return _describe_errors(errors) or None
    return "; ".join(removed_inputs(validated)) or None


def require_success[TResult](
    result: AdapterResult[TResult],
    failure_message: str = "Operation failed",
    *,
    context: str | None = None,
    with_data: bool = False,
) -> AdapterResult[TResult]:
    """Return ``result`` when it succeeded; raise otherwise.

    Mirrors the ``if result.is_success: ... else: error`` the tools used before
    the boundary, so anything that is not a success - including a warning - is
    reported as a failure. Tools that treat a warning as success check
    ``result.status`` themselves before calling this.

    Args:
        result: The adapter result to check.
        failure_message: Message used when the adapter gave none.
        context: Prefix naming what failed, e.g. ``"Failed to create part"``,
            giving ``"<context>: <adapter error>"``.
        with_data: Return the adapter's ``data`` with the error, for tools whose
            failure data is the diagnosis (e.g. ``rebuild_model``). A dialog
            SolidWorks showed (``data.dialog``) or files waiting for the
            user's confirmation (``data.confirm_with``) are always returned.

    Raises:
        ToolOperationError: Carrying the adapter's message and timing.
    """
    if not result.is_success:
        message = str(result.error or failure_message)
        raise ToolOperationError(
            f"{context}: {message}" if context else message,
            result.execution_time,
            result.data if with_data or _always_returned(result.data) else None,
        )
    return result


#: Error data every tool returns, whatever ``with_data`` says: the agent
#: needs it to answer the error (``solidworks_dialog``, ``confirmation_required``).
_ALWAYS_RETURNED_KEYS = frozenset({"dialog", "confirm_with"})


def _always_returned(data: Any) -> bool:
    return isinstance(data, dict) and not _ALWAYS_RETURNED_KEYS.isdisjoint(data)


class ContentReply(dict[str, Any]):
    """A tool's reply carrying MCP content to send beside it (:func:`with_content`).

    Attributes:
        content: The content, sent after the reply's own text block.
    """

    content: tuple[Any, ...] = ()


def with_content(reply: dict[str, Any], *content: Any) -> dict[str, Any]:
    """``reply`` with MCP content to send beside it, e.g. the picture an export wrote.

    The boundary sends the reply as the call's structured content and as its
    first text block, then each item of ``content`` (a FastMCP ``Image``,
    ``Audio`` or ``File``, or an MCP content block) as a block of its own: the
    wrapped tool returns that ``ToolResult``, however it was called. A tool
    that sends content only to a client (``export_image``) checks for its
    MCP ``Context`` first, so a direct call still gets a dict.

    Args:
        reply: The tool's reply.
        *content: What to send beside it.

    Returns:
        dict[str, Any]: The reply, carrying ``content``.
    """
    carried = ContentReply(reply)
    carried.content = content
    return carried


#: ``SOLIDWORKS_MCP_TIMING`` values that put a ``timing`` breakdown in replies.
_TRUTHY = frozenset({"1", "true", "yes", "on"})


def timing_in_replies() -> bool:
    """Whether ``SOLIDWORKS_MCP_TIMING`` asks for ``timing`` in every reply."""
    return os.getenv("SOLIDWORKS_MCP_TIMING", "").strip().lower() in _TRUTHY


def error_payload(
    message: str,
    classification: Classification,
    execution_time: float | None = None,
    data: Any = None,
) -> dict[str, Any]:
    """Build the spec's error payload."""
    payload: dict[str, Any] = {
        "status": "error",
        "message": message,
        "error_type": classification.error_type,
        "hint": classification.hint,
    }
    payload["execution_time"] = execution_time
    if data is not None:
        payload["data"] = data
    return payload


def model_parameters(fn: Callable[..., Any]) -> dict[str, type[BaseModel]]:
    """The parameters of ``fn`` annotated with a pydantic model.

    A parameter counts when its annotation is a model, or a model ``| None``.

    Args:
        fn: The tool function.

    Returns:
        dict[str, type[BaseModel]]: Parameter name to its model; empty when
        the annotations can't be resolved (a model defined inside a function).
    """
    try:
        hints = typing.get_type_hints(fn)
    except NameError:
        return {}
    models: dict[str, type[BaseModel]] = {}
    for name, hint in hints.items():
        options = (
            typing.get_args(hint)
            if isinstance(hint, types.UnionType)
            or typing.get_origin(hint) is typing.Union
            else (hint,)
        )
        found = [o for o in options if isinstance(o, type) and issubclass(o, BaseModel)]
        if name != "return" and len(found) == 1:
            models[name] = found[0]
    return models


#: The ``document`` argument a document tool gets (see ``target_document``).
_DOCUMENT_ANNOTATION = Annotated[str | None, Field(description=DOCUMENT_DESCRIPTION)]


def _add_document_parameter(fn: Callable[..., Any], wrapper: Any) -> None:
    """Give ``wrapper`` a keyword-only ``document`` after ``fn``'s parameters.

    FastMCP builds the tool's input schema from ``inspect.signature`` and
    ``typing.get_type_hints``, so both get the new parameter.
    """
    signature = inspect.signature(fn)
    document = inspect.Parameter(
        "document",
        inspect.Parameter.KEYWORD_ONLY,
        default=None,
        annotation=_DOCUMENT_ANNOTATION,
    )
    wrapper.__signature__ = signature.replace(
        parameters=[*signature.parameters.values(), document]
    )
    wrapper.__annotations__ = {
        **getattr(fn, "__annotations__", {}),
        "document": _DOCUMENT_ANNOTATION,
    }


def _document_notice(adapter: Any) -> str | None:
    """The adapter's one-time warning about a shared document, if any."""
    take = getattr(adapter, "take_document_notice", None)
    notice = take() if callable(take) else None
    return notice if isinstance(notice, str) and notice else None


#: What a tool returns when the server isn't connected to SolidWorks: "Not
#: connected to SolidWorks", or "No active model" from the tools that look
#: for the active document first.
_NOT_CONNECTED_ERRORS = frozenset({"solidworks_unavailable", "no_active_document"})


def _explain_not_connected(reply: dict[str, Any], adapter: Any) -> None:
    """Say why the server isn't connected in an error that comes from it.

    A connect that bound nothing because of ``SOLIDWORKS_MCP_SOLIDWORKS_PID``
    (that process isn't running, every SolidWorks has another server) leaves
    its reason with the adapter (``connection_problem``). Without it the agent
    sees only "No active model" or "Not connected", and the setting it must
    tell the user about never shows.
    """
    if reply.get("error_type") not in _NOT_CONNECTED_ERRORS:
        return
    read = getattr(adapter, "connection_problem", None)
    problem = read() if callable(read) else None
    if not isinstance(problem, str) or not problem:
        return
    classification = _CLASSIFIER.classify(problem)
    reply["message"] = f"{problem} (The tool said: {reply.get('message')})"
    reply["error_type"] = classification.error_type
    reply["hint"] = classification.hint


async def _use_document(adapter: Any, document: str, tool_name: str) -> None:
    """Make ``document`` the active document, or refuse the call.

    Raises:
        ToolOperationError: When it isn't open (``not_found``) or SolidWorks
            can't be reached; the tool was not run.
    """
    chosen = await adapter.use_document(document)
    if not chosen.is_success:
        raise ToolOperationError(
            f"{tool_name} was not run: could not make {document!r} the active "
            f"document: {chosen.error}",
            chosen.execution_time,
        )


def _finish(
    result: dict[str, Any],
    server_s: float,
    timing: CallTiming,
    warning: str | None,
    adapter: Any,
) -> Any:
    """What the boundary returns for a tool's reply or error payload.

    Logs the call's timing line. A success gets its warnings and
    ``server_time_s``; an error for want of a connection gets the reason the
    server isn't connected, when the adapter knows it. With
    ``SOLIDWORKS_MCP_TIMING=1`` any reply gets ``timing``. Content the tool
    sent beside its reply (:func:`with_content`) makes it a ``ToolResult``:
    the reply as structured content and first text block, then the content.

    Args:
        result: The tool's reply, or the boundary's error payload.
        server_s: The call's whole time in the server.
        timing: Where that time went.
        warning: The tool's support-level warning, if any.
        adapter: The adapter, for its shared-document warning and the reason
            it isn't connected.

    Returns:
        The reply dict, or a ``ToolResult`` carrying it and the content.
    """
    logger.info("{}", timing.summary(server_s))
    content = result.content if isinstance(result, ContentReply) else ()
    reply = dict(result)
    if reply.get("status") == "success":
        # A tool's own warning (e.g. a cut that removed nothing) comes first.
        extra = [w for w in (warning, _document_notice(adapter)) if w]
        if extra:
            own = reply.get("warning")
            reply["warning"] = " ".join([own, *extra] if own else extra)
        reply["server_time_s"] = round(server_s, 3)
    elif reply.get("status") == "error":
        _explain_not_connected(reply, adapter)
    if timing_in_replies():
        reply["timing"] = timing.breakdown(server_s)
    if not content:
        return reply
    return ToolResult(content=[reply, *content], structured_content=reply)


def tool_boundary(
    fn: Callable[..., Awaitable[dict[str, Any]]],
    classifier: ErrorClassifier = _CLASSIFIER,
    warning: str | None = None,
    adapter: Any = None,
) -> Callable[..., Awaitable[Any]]:
    """Wrap an async tool so every failure becomes an error payload.

    ``functools.wraps`` keeps the signature, so FastMCP builds the same input
    schema for the wrapped tool.

    Args:
        fn: The tool function.
        classifier: Names the failure in an error payload.
        warning: Added as ``warning`` to every successful result (a beta or
            experimental tool's level), after any warning of the tool's own;
            errors carry a ``hint`` instead.
        adapter: The SolidWorks adapter. With it, a tool that acts on a
            document takes ``document`` (activated before the tool runs), and
            a successful result carries the adapter's shared-document
            warning once.

    A dict passed where the tool expects its input model is validated as
    that model first, so a script can call any tool function with a dict, as
    an MCP client effectively does. An input the tool no longer takes
    (``input_compat.REMOVED_INPUTS``) is refused as invalid input before the
    tool runs. Every call is timed (:func:`timed_call`): a success carries
    ``server_time_s``, and the server log gets one line per call.

    Returns:
        The wrapped tool. It returns the reply dict, or a ``ToolResult`` when
        the tool sent content beside its reply (:func:`with_content`).
    """
    tool_name = fn.__name__
    models = model_parameters(fn)
    signature = inspect.signature(fn)
    with_document = adapter is not None and takes_document(tool_name, tool_family(fn))

    def with_models(
        args: tuple[Any, ...], kwargs: dict[str, Any]
    ) -> inspect.BoundArguments:
        bound = signature.bind_partial(*args, **kwargs)
        for name, model in models.items():
            if isinstance(bound.arguments.get(name), dict):
                bound.arguments[name] = normalize_input(bound.arguments[name], model)
            value = bound.arguments.get(name)
            removed = removed_inputs(value) if isinstance(value, BaseModel) else []
            if removed:
                raise InvalidInputError("; ".join(removed))
        return bound

    async def run(
        elapsed: Callable[[], float], args: tuple[Any, ...], kwargs: dict[str, Any]
    ) -> dict[str, Any]:
        """The tool's reply, or the error payload for what it raised."""
        document = kwargs.pop("document", None) if with_document else None
        try:
            bound = with_models(args, kwargs)
            if document:
                await _use_document(adapter, document, tool_name)
            return await fn(*bound.args, **bound.kwargs)
        except InvalidInputError as exc:
            return error_payload(
                f"Invalid input: {exc}",
                Classification(INVALID_INPUT, _INVALID_INPUT_HINT),
                elapsed(),
            )
        except ValidationError as exc:
            return error_payload(
                f"Invalid input: {describe_validation_error(exc)}",
                Classification(INVALID_INPUT, _INVALID_INPUT_HINT),
                elapsed(),
            )
        except UnsupportedOperationError as exc:
            return error_payload(
                str(exc),
                Classification(NOT_SUPPORTED, NOT_SUPPORTED_HINT),
                elapsed(),
            )
        except ToolOperationError as exc:
            message = str(exc)
            # Adapter guards (wrong document type, no active model) reject a
            # call before timing it; fall back to the tool's own wall time.
            timing = exc.execution_time if exc.execution_time is not None else elapsed()
            return error_payload(
                message,
                exc.classification or classifier.classify(message),
                timing,
                exc.data,
            )
        except Exception as exc:
            logger.exception("Tool {} raised", tool_name)
            message = f"{tool_name} failed: {type(exc).__name__}: {exc}"
            return error_payload(
                message,
                classifier.classify(str(exc), exc, fallback=INTERNAL),
                elapsed(),
            )

    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        started = time.perf_counter()

        def elapsed() -> float:
            return time.perf_counter() - started

        with timed_call(tool_name) as timing:
            result = await run(elapsed, args, kwargs)
        return _finish(result, elapsed(), timing, warning, adapter)

    if with_document:
        _add_document_parameter(fn, wrapper)
    wrapper.__tool_boundary__ = True  # type: ignore[attr-defined]
    return wrapper


def takes_input(fn: Callable[..., Any]) -> bool:
    """Whether a tool function takes an input, positionally.

    The boundary gives document tools a keyword-only ``document``, so a tool
    with no input of its own still has a parameter; only the others count.
    """
    return any(
        p.kind is not inspect.Parameter.KEYWORD_ONLY
        for p in inspect.signature(fn).parameters.values()
    )


def has_tool_boundary(fn: Any) -> bool:
    """True when ``fn`` was wrapped by :func:`tool_boundary`."""
    return bool(getattr(fn, "__tool_boundary__", False))


def tool_family(fn: Callable[..., Any]) -> str:
    """The family tag of a tool: the name of the module that defines it.

    Args:
        fn: The tool function.

    Returns:
        str: The module's last dotted part, e.g. ``"modeling"``.
    """
    return fn.__module__.rsplit(".", 1)[-1]


class ToolRegistrar:
    """A FastMCP stand-in whose ``tool()`` applies :func:`tool_boundary` first.

    It also gives each tool its title and behaviour hints from the hints
    table, its family tag (see :func:`tool_family`), and its support level
    from the levels table: a ``level:<level>`` tag, a ``group:<group>`` tag
    and, for a beta tool, a ``warning`` on success. Given the adapter, document tools take
    ``document`` (see :func:`tool_boundary`). Everything else is forwarded to
    the wrapped server unchanged.
    """

    def __init__(
        self,
        mcp: Any,
        classifier: ErrorClassifier = _CLASSIFIER,
        hints: Mapping[str, ToolHints] = TOOL_HINTS,
        levels: Mapping[str, Support] = SUPPORT_LEVELS,
        adapter: Any = None,
    ) -> None:
        self._mcp = mcp
        self._classifier = classifier
        self._hints = hints
        self._levels = levels
        self._adapter = adapter

    def _support(self, name: str) -> Support:
        """The support entry of a tool being registered.

        Raises:
            KeyError: If the tool has no entry in the levels table.
        """
        support = self._levels.get(name)
        if support is None:
            raise KeyError(
                f"Tool {name!r} has no entry in tools/support_levels.py; add its "
                "support level (stable, beta, experimental or planned) there."
            )
        return support

    def _metadata(
        self, fn: Callable[..., Any], kwargs: dict[str, Any]
    ) -> dict[str, Any]:
        """The registration kwargs with the tool's title, hints and tag added.

        Explicit ``title``/``annotations``/``description`` kwargs win over
        the tables; tags are merged and include ``group:<group>`` (see
        ``tools/tool_groups.py``). A beta or experimental tool's
        description opens with its level sentence.

        Args:
            fn: The tool function being registered.
            kwargs: The keyword arguments given to ``tool()``.

        Returns:
            dict[str, Any]: The keyword arguments to pass on to FastMCP.

        Raises:
            KeyError: If the tool has no entry in the hints or levels table.
        """
        name = kwargs.get("name") or fn.__name__
        hints = self._hints.get(name)
        if hints is None:
            raise KeyError(
                f"Tool {name!r} has no entry in tools/tool_hints.py; add its "
                "title and read-only / destructive / idempotent hints there."
            )
        merged = dict(kwargs)
        merged.setdefault("title", hints.title)
        merged.setdefault("annotations", hints.annotations())
        support = self._support(name)
        family = tool_family(fn)
        merged["tags"] = {
            family,
            f"level:{support.level.value}",
            group_tag(group_for(name, family)),
            *(kwargs.get("tags") or ()),
        }
        note = support.note()
        if note is not None and "description" not in kwargs:
            body = parse_docstring(fn).description
            merged["description"] = "\n\n".join(filter(None, (note, body)))
        return merged

    def _wrap(self, fn: Callable[..., Awaitable[dict[str, Any]]], name: str) -> Any:
        """The tool inside the boundary, with its level's success warning."""
        return tool_boundary(
            fn, self._classifier, self._support(name).warning(), self._adapter
        )

    @classmethod
    def of(cls, mcp: Any, adapter: Any = None) -> ToolRegistrar:
        """Wrap ``mcp`` unless it already is a registrar (idempotent).

        Every ``register_<area>_tools`` starts with
        ``mcp = with_tool_boundary(mcp, adapter)`` so its tools get the
        boundary however the module is registered.
        """
        if isinstance(mcp, cls):
            if adapter is not None and mcp._adapter is None:
                mcp._adapter = adapter
            return mcp
        return cls(mcp, adapter=adapter)

    def tool(self, *args: Any, **kwargs: Any) -> Any:
        """Same contract as ``FastMCP.tool``, with the boundary and hints applied."""
        if args and callable(args[0]) and len(args) == 1 and not kwargs:
            fn = args[0]
            return self._mcp.tool(**self._metadata(fn, {}))(self._wrap(fn, fn.__name__))

        if args and isinstance(args[0], str):
            kwargs = {"name": args[0], **kwargs}
            args = args[1:]

        def decorator(fn: Callable[..., Awaitable[dict[str, Any]]]) -> Any:
            register = self._mcp.tool(*args, **self._metadata(fn, kwargs))
            return register(self._wrap(fn, kwargs.get("name") or fn.__name__))

        return decorator

    def __getattr__(self, name: str) -> Any:
        return getattr(self._mcp, name)


def with_tool_boundary[TServer](mcp: TServer, adapter: Any = None) -> TServer:
    """Return ``mcp`` wrapped in a :class:`ToolRegistrar` (typed as ``mcp``).

    The registrar duck-types the FastMCP surface the tool modules use
    (``tool()`` plus attribute forwarding), so modules keep their annotations.

    Args:
        mcp: The FastMCP server (or a registrar already).
        adapter: The SolidWorks adapter the tools use, for ``document``.
    """
    return cast(TServer, ToolRegistrar.of(mcp, adapter))
