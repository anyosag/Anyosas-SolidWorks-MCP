"""Automation tools for SolidWorks MCP Server.

Use these when the workflow is already defined and you need repeatable execution.
Recommended order: generate_vba_code for complex steps, record or stop a macro when a
manual flow should be captured, batch_process_files for many files, manage_design_table
for configuration-driven variants, execute_workflow for scripted pipelines,
create_template for reusable standards, and optimize_performance for tuning.
"""

import inspect
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from fastmcp import Context, FastMCP
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..adapters.base import SolidWorksAdapter
from ..adapters.solidworks import limits
from ..adapters.solidworks.sketch_points import POINT_GETTERS
from ..adapters.solidworks.summary_reuse import reusing_summaries
from .error_classifier import INVALID_INPUT, OPERATION_FAILED, Classification
from .export import ExportImageInput, reply_picture
from .input_compat import CompatInput
from .modeling import dependents_warning
from .schema_compaction import _is_alias
from .sketching import ENTITY_STEP_TOOLS, draw_entity_steps
from .support_levels import SUPPORT_LEVELS, SupportLevel
from .tool_boundary import (
    InvalidInputError,
    ToolOperationError,
    UnsupportedOperationError,
    error_payload,
    input_model,
    input_problems,
    normalize_input,
    require_capability,
    require_success,
    takes_input,
    with_content,
    with_tool_boundary,
)
from .tool_hints import TOOL_HINTS

# Input schemas using Python 3.14 built-in types


class GenerateVBAInput(CompatInput):
    """Input schema for generating VBA code.

    Attributes:
        code_style (str): The code style value.
        include_error_handling (bool): The include error handling value.
        operation_description (str | None): The operation description value.
        operation_type (str | None): The operation type value.
        parameters (dict[str, Any]): The parameters value.
        target_document (str): The target document value.
    """

    operation_description: str | None = Field(
        default=None, description="Description of the operation to generate VBA for"
    )
    operation_type: str | None = Field(default=None, description="Operation type alias")
    parameters: dict[str, Any] = Field(
        default_factory=dict, description="Operation parameters"
    )
    target_document: str = Field(
        default="Part", description="Target document type (Part, Assembly, Drawing)"
    )
    include_error_handling: bool = Field(
        default=True, description="Include error handling in generated code"
    )
    code_style: str = Field(
        default="professional",
        description="Code style (simple, professional, advanced)",
    )

    def model_post_init(self, __context: Any) -> None:
        """Provide model post init support for the generate vbainput.

        Args:
            __context (Any): The context value.

        Returns:
            None: None.
        """
        if self.operation_description is None:
            self.operation_description = self.operation_type or "SolidWorks Operation"


VBAGenerationInput = GenerateVBAInput


class RecordMacroInput(CompatInput):
    """Input schema for macro recording.

    Attributes:
        auto_start (bool): The auto start value.
        capture_keyboard (bool): The capture keyboard value.
        capture_mouse (bool): The capture mouse value.
        description (str): The description value.
        macro_name (str | None): The macro name value.
        output_file (str | None): The output file value.
        recording_mode (str | None): The recording mode value.
        recording_name (str | None): The recording name value.
    """

    macro_name: str | None = Field(
        default=None, description="Name for the recorded macro"
    )
    recording_name: str | None = Field(default=None, description="Recording name alias")
    output_file: str | None = Field(default=None, description="Output file alias")
    recording_mode: str | None = Field(default=None, description="Recording mode alias")
    capture_mouse: bool = Field(default=True, description="Capture mouse actions")
    capture_keyboard: bool = Field(default=True, description="Capture keyboard actions")
    description: str = Field(
        default="", description="Description of the macro functionality"
    )
    auto_start: bool = Field(default=True, description="Automatically start recording")

    def model_post_init(self, __context: Any) -> None:
        """Provide model post init support for the record macro input.

        Args:
            __context (Any): The context value.

        Returns:
            None: None.
        """
        if self.macro_name is None:
            self.macro_name = self.recording_name or "Recorded Macro"


class BatchProcessInput(CompatInput):
    """Input schema for batch processing.

    Attributes:
        batch_operation (str | None): The batch operation value.
        file_pattern (str | None): The file pattern value.
        filter_patterns (list[str]): The filter patterns value.
        operation (str | None): The operation value.
        operation_type (str | None): The operation type value.
        parallel_processing (bool): The parallel processing value.
        recursive (bool): The recursive value.
        source_directory (str): The source directory value.
        target_format (str | None): The target format value.
    """

    source_directory: str = Field(description="Directory containing SolidWorks files")
    operation_type: str | None = Field(
        default=None,
        description="Type of operation (rebuild, save_as, export, update_properties)",
    )
    batch_operation: str | None = Field(
        default=None, description="Batch operation alias"
    )
    target_format: str | None = Field(
        default=None, description="Target format for export operations"
    )
    file_pattern: str | None = Field(default=None, description="File pattern alias")
    parallel_processing: bool = Field(
        default=False, description="Parallel processing alias"
    )
    operation: str | None = Field(default=None, description="Operation alias")
    recursive: bool = Field(
        default=False, description="Process subdirectories recursively"
    )
    filter_patterns: list[str] = Field(
        default=["*.sldprt", "*.sldasm"], description="File patterns to process"
    )

    def model_post_init(self, __context: Any) -> None:
        """Provide model post init support for the batch process input.

        Args:
            __context (Any): The context value.

        Returns:
            None: None.
        """
        if self.operation_type is None:
            self.operation_type = self.batch_operation or self.operation or "export"


class DesignTableInput(CompatInput):
    """Input schema for design table operations.

    Attributes:
        auto_create_configurations (bool): The auto create configurations value.
        auto_update (bool): The auto update value.
        configurations (list[str]): The configurations value.
        create_configurations (bool): The create configurations value.
        excel_file (str | None): The excel file value.
        model_path (str | None): The model path value.
        operation (str | None): The operation value.
        parameters (list[str]): The parameters value.
        table_file (str | None): The table file value.
        table_type (str | None): The table type value.
    """

    table_type: str | None = Field(
        default=None, description="Type of design table (create, update, import)"
    )
    model_path: str | None = Field(default=None, description="Model path alias")
    table_file: str | None = Field(default=None, description="Design table file alias")
    operation: str | None = Field(default=None, description="Operation alias")
    auto_update: bool = Field(default=False, description="Auto update alias")
    create_configurations: bool = Field(
        default=False, description="Create configurations alias"
    )
    auto_create_configurations: bool = Field(
        default=False, description="Auto-create alias"
    )
    excel_file: str | None = Field(
        default=None, description="Excel file path for import/export"
    )
    parameters: list[str] = Field(
        default=[], description="Parameters to include in design table"
    )
    configurations: list[str] = Field(default=[], description="Configuration names")

    def model_post_init(self, __context: Any) -> None:
        """Provide model post init support for the design table input.

        Args:
            __context (Any): The context value.

        Returns:
            None: None.
        """
        if self.table_type is None:
            self.table_type = self.operation or "create"
        if self.create_configurations:
            self.auto_create_configurations = True


#: The most steps one workflow runs. Nothing else depends on it but the
#: rollback's guard; progress after each step keeps the client's idle timeout
#: from running out. It is checked in the tool, not the schema, so a longer
#: list gets a clear ``invalid_input`` rather than a pydantic error.
MAX_WORKFLOW_STEPS = 200


def too_many_steps(count: int) -> str:
    """The ``invalid_input`` message for a workflow longer than the cap."""
    calls = -(-count // MAX_WORKFLOW_STEPS)
    return (
        f"steps: a workflow runs at most {MAX_WORKFLOW_STEPS} steps, and this one "
        f"has {count}; nothing ran. Split it into {calls} calls of at most "
        f"{MAX_WORKFLOW_STEPS} steps, run one after another. Each call numbers its "
        "steps from 0 and can use only its own steps' replies: a '$steps.<id>' "
        "reference keeps working wherever its step lands in the same call, a "
        "'$steps.<index>' one must be renumbered, and a value from an earlier call "
        "goes in as a literal, read from that call's reply."
    )


#: Steps that change which names the feature tree holds, or where new
#: features go. Rollback deletes what wasn't in the tree at the start, so
#: after one of these it could delete a feature the user already had.
_UNTRACKED_STEPS = frozenset(
    {
        "rename_feature",
        "delete_feature",
        "undo",
        "set_rollback",
        "open_model",
        "close_model",
    }
)


#: The steps that can't change a solid body, so the last feature's after
#: summary still describes the part when the next feature reads its before
#: (``summary_reuse``): a new sketch and what is drawn in it, reference
#: geometry, a rename, a selection, and every tool ``tool_hints`` marks
#: read-only. Not edit_sketch: closing an edited sketch rebuilds the features
#: on it. Any other step, failed step or step on its own document drops the
#: summary, so the next feature reads the part again.
_KEEPS_SOLIDS = frozenset(
    {
        "create_sketch",
        "exit_sketch",
        *ENTITY_STEP_TOOLS,
        "add_polygon",
        "add_ellipse",
        "add_spline",
        "add_sketch_text",
        "add_outlines",
        "add_sketch_geometry",
        "add_sketch_constraint",
        "add_sketch_dimension",
        "sketch_linear_pattern",
        "sketch_circular_pattern",
        "sketch_mirror",
        "sketch_offset",
        "create_reference_plane",
        "create_axis",
        "create_reference_point",
        "rename_feature",
        "select_edges",
        "select_face_edges",
        "select_feature",
    }
) | frozenset(name for name, hints in TOOL_HINTS.items() if hints.read_only)


#: The tools that save a document: the active one, or the step's `document`.
#: Without `file_path` they save it in place, the saves `skip_repeated_saves`
#: skips when a later step makes the same one.
_SAVE_TOOLS = frozenset({"save_file", "save_part", "save_assembly"})

#: Tools that take `document` but close, rename, open, insert or read
#: documents or their files. A save before one of them is never left to a
#: later save of its document: the step may need the file as saved there, or
#: may close the document. A save to a new path (it renames the document) and
#: a tool that takes no `document` (it picks its own documents, or runs a
#: macro or API code) end such a run too.
_ENDS_REPEATED_SAVES = frozenset(
    {
        "add_drawing_view",
        "close_model",
        "create_drawing_view",
        "create_technical_drawing",
        "edit_save_bodies",
        "export_assembly_parts_stl",
        "import_model",
        "insert_component",
        "insert_part",
        "resplit_bodies",
        "save_as",
        "save_body_as_part",
    }
)

#: The status of a save step ``skip_repeated_saves`` skipped.
_SKIPPED = "skipped"

#: The fields of a step in its long form; any other key is a short form's tool.
_STEP_FIELDS = frozenset({"tool", "id", "arguments", "document"})


def _short_form_schema(schema: dict[str, Any]) -> None:
    """Let a step's listed schema take the short form, ``{"add_circle": {...}}``.

    A client that checks a call against the schema would refuse the short
    form otherwise: ``tool`` was required and no other key allowed.
    """
    schema.pop("required", None)
    schema["additionalProperties"] = {
        "type": "object",
        "description": (
            "Short form: the tool's name as the key and its arguments as the "
            "value, e.g. {'add_circle': {'center_x': 0, 'center_y': 0, 'radius': 5}}"
        ),
    }


class WorkflowStep(BaseModel):
    """One step of a workflow: a tool, its arguments and, optionally, its document.

    ``{"add_circle": {...}}`` is short for ``{"tool": "add_circle",
    "arguments": {...}}``; ``id`` and ``document`` may stand beside either.

    Attributes:
        tool (str): The tool's name, e.g. ``create_sketch``.
        id (str | None): A name later steps' references can use.
        arguments (dict[str, Any]): Its input: the tool's own fields
            (``{"input_data": {...}}`` is unwrapped too).
        document (str | None): The open document to run it on.
    """

    model_config = ConfigDict(extra="forbid", json_schema_extra=_short_form_schema)

    @model_validator(mode="before")
    @classmethod
    def _short_form(cls, data: Any) -> Any:
        """Read ``{"<tool>": {...}}`` as ``{"tool": "<tool>", "arguments": {...}}``."""
        if not isinstance(data, dict) or "tool" in data or "arguments" in data:
            return data
        named = [key for key in data if key not in _STEP_FIELDS]
        if len(named) != 1:
            return data
        (tool,) = named
        arguments = data[tool]
        if not isinstance(arguments, dict | None):
            raise ValueError(
                f"{tool!r} is not a step field (tool, arguments, id, document); "
                f"as a short step, {{{tool!r}: {{...}}}}, its value must be the "
                f"tool's arguments, an object, not {arguments!r}"
            )
        rest = {key: value for key, value in data.items() if key != tool}
        return {"tool": tool, "arguments": arguments or {}, **rest}

    tool: str = Field(description="The tool to call, e.g. 'create_sketch'")
    id: str | None = Field(
        default=None,
        description=(
            "A name for this step, so later steps can take values from its reply "
            "as '$steps.<id>.<path>', e.g. id 'plane_x' and "
            "'$steps.plane_x.plane.name'. Letters, digits and _, not starting "
            "with a digit; each id once per workflow"
        ),
    )
    arguments: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "The tool's own fields, e.g. {'depth': 5}, with no input_data "
            "wrapper. A string value that is exactly '$steps.<step>.<path>' "
            "becomes the value at that dotted path in an earlier step's reply; "
            "<step> is the step's index from 0 or its id, e.g. "
            "'$steps.3.fillet.name' or "
            "'$steps.round.fillet.name' (a number in the path picks a list "
            "item). A 'document' key here is the step's document."
        ),
    )
    document: str | None = Field(
        default=None,
        description=(
            "The open document to run this step on (title, file name or path), "
            "made the active document first. Only for tools that take "
            "`document`; leave it out to use the active document."
        ),
    )


class WorkflowInput(CompatInput):
    """Input schema for running tool steps in order.

    Attributes:
        workflow_name (str): A name for the run, used in its messages.
        steps (list[WorkflowStep]): The steps, run one after another.
        rollback_on_error (bool): Remove what the steps built when one fails.
        skip_repeated_saves (bool): Skip a save that a later step makes again.
        detail (str): How much of each step's reply to return.
    """

    workflow_name: str = Field(
        default="workflow", description="A name for the run, used in its messages"
    )
    steps: list[WorkflowStep] = Field(
        min_length=1,
        description=(
            "The steps, run one after another: each a {tool, arguments} pair, "
            "with an optional document, e.g. {'tool': 'add_line', 'arguments': "
            "{'x1': 0, 'y1': 0, 'x2': 10, 'y2': 0}}, or the short form "
            "{'add_line': {'x1': 0, 'y1': 0, 'x2': 10, 'y2': 0}}. At most "
            f"{MAX_WORKFLOW_STEPS} steps; split a longer list into several calls"
        ),
    )
    rollback_on_error: bool = Field(
        default=False,
        description=(
            "When a step fails, delete the features and sketches the earlier "
            "steps added to the document that was active at the start"
        ),
    )
    skip_repeated_saves: bool = Field(
        default=False,
        description=(
            "Skip a save step when a later step saves the same document again. "
            "A step that saves in place (save_file, save_part or save_assembly "
            "without file_path) is skipped, with status 'skipped', when a later "
            "step makes the same save (same document and "
            "overwrite_modified_references) and no step between them names "
            "another document, saves to a new path, opens, creates, activates, "
            "closes, inserts, moves or copies documents, makes drawings, "
            "exports an assembly's parts, uses Save Bodies, or takes no "
            "`document` (a macro). The last save runs where it stands, so the "
            "file ends as it would without skipping; if the workflow stops "
            "before it, the skipped saves were not made (`data.skipped_saves`)"
        ),
    )
    detail: Literal["summary", "full"] = Field(
        default="summary",
        description=(
            "'summary': each step that worked gives its status, message, own "
            "warning and small facts (the scalar values of its reply and of each "
            "object in it, such as `extrusion.name`, measurements, a value or a "
            "point with its units, such as `mass_properties.volume`, and the "
            "checks `measured_change`, `mesh_check` and `file_check`) and, for "
            "a read step, its answer, such as `verify_model`'s `checks` or a "
            "`list_*` tool's list (`export_image`: its file and the check's "
            "verdict); 'full': each step's whole reply, as "
            "`result`. A failed step always gives its whole reply."
        ),
    )


#: A step argument that starts with this is a reference to an earlier
#: step's reply, and must have the form ``$steps.<step>.<dotted.path>``,
#: ``<step>`` being the step's index or its ``id``.
_REFERENCE_PREFIX = "$steps."
#: A step's ``id``: a name that can't be read as an index.
_STEP_ID = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_REFERENCE = re.compile(
    r"\$steps\.([0-9]+|[A-Za-z_][A-Za-z0-9_]*)\.([^.]+(?:\.[^.]+)*)"
)
_REFERENCE_HINT = (
    "Name a path that is in that step's reply; the message lists what is at "
    "the point it stopped. Run the workflow with detail 'full' to see every "
    "step's whole reply."
)
#: The points of a sketch entity a reference may name one past its id, as
#: ``add_sketch_constraint`` and ``add_sketch_dimension`` take them
#: (``'<id>.center'``, ``.start``, ``.end``): ``$steps.c.circle.id.center``
#: is ``"Circle_1.center"``.
_ENTITY_POINTS = frozenset(POINT_GETTERS)
#: The reply values a summary keeps.
_SCALARS = (str, int, float, bool, type(None))


@dataclass(frozen=True)
class _Reference:
    """A ``$steps.<step>.<path>`` argument, checked to name an earlier step.

    Attributes:
        text: The argument as written.
        step: The index of the step it names.
        path: The dotted path into that step's reply.
        name: The step as written: its index or its id.
    """

    text: str
    step: int
    path: tuple[str, ...]
    name: str


@dataclass(frozen=True)
class _PlannedStep:
    """A checked step: its tool function and what to call it with.

    Attributes:
        tool: The tool's name.
        fn: The registered tool function (inside its boundary).
        call: ``{"arguments": ..., "document": ...}``, with each reference
            parsed into a :class:`_Reference`.
        id: The step's ``id``, when it has one.
    """

    tool: str
    fn: Any
    call: dict[str, Any]
    id: str | None = None


def _step_ids(steps: list[WorkflowStep]) -> dict[str, int]:
    """Each step ``id`` and the index of its step, checked before anything runs.

    Raises:
        InvalidInputError: For an id that isn't a name (letters, digits and
            ``_``, not starting with a digit), or one two steps give.
    """
    ids: dict[str, int] = {}
    for index, step in enumerate(steps):
        if step.id is None:
            continue
        if _STEP_ID.fullmatch(step.id) is None:
            raise InvalidInputError(
                f"steps.{index}.id: {step.id!r} is not an id; use letters, digits "
                "and _, not starting with a digit, e.g. 'plane_x'"
            )
        if step.id in ids:
            raise InvalidInputError(
                f"steps.{index}.id: {step.id!r} is already the id of step "
                f"{ids[step.id]}; give each step its own id"
            )
        ids[step.id] = index
    return ids


def _map_leaves(value: Any, where: str, change: Callable[[str, Any], Any]) -> Any:
    """``value`` with ``change(where, leaf)`` applied to each leaf of its dicts and lists."""
    if isinstance(value, dict):
        return {
            key: _map_leaves(item, f"{where}.{key}", change)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [
            _map_leaves(item, f"{where}.{number}", change)
            for number, item in enumerate(value)
        ]
    return change(where, value)


def _split_document(
    index: int, step: WorkflowStep
) -> tuple[dict[str, Any], Any, str | None]:
    """A step's arguments without ``document``, unwrapped from ``input_data``.

    Args:
        index: The step's index, for messages.
        step: The step.

    Returns:
        tuple[dict[str, Any], Any, str | None]: The tool's arguments, the
        step's document (None to use the active one), and the problem when
        the document isn't a string or two different ones are given.
    """
    arguments = dict(step.arguments)
    given = [step.document, arguments.pop("document", None)]
    wrapped = arguments.get("input_data")
    if set(arguments) == {"input_data"} and isinstance(wrapped, dict | None):
        arguments = dict(wrapped or {})
        given.append(arguments.pop("document", None))
    for document in given:
        if not isinstance(document, str | None):
            return (
                arguments,
                None,
                f"steps.{index}: document must be the title, file name or path "
                f"of an open document, not {document!r}",
            )
    documents = list(dict.fromkeys(d for d in given if d is not None))
    if len(documents) > 1:
        return (
            arguments,
            None,
            f"steps.{index}: document is given more than once, as "
            + " and ".join(map(repr, documents))
            + "; give it once",
        )
    return arguments, documents[0] if documents else None, None


def _takes_document(fn: Any) -> bool:
    """Whether a tool function takes the boundary's keyword-only ``document``."""
    parameter = inspect.signature(fn).parameters.get("document")
    return parameter is not None and parameter.kind is inspect.Parameter.KEYWORD_ONLY


def _parse_references(
    value: Any, where: str, index: int, ids: dict[str, int]
) -> tuple[Any, list[str]]:
    """``value`` with each ``$steps.`` string parsed into a :class:`_Reference`.

    Args:
        value: A step's call (its arguments and document).
        where: Its place, for messages: ``steps.<index>``.
        index: The step's index.
        ids: Every step's ``id`` and index (:func:`_step_ids`).

    Returns:
        tuple[Any, list[str]]: The parsed value, and a problem for each
        reference not of the form ``$steps.<step>.<path>``, naming an id no
        step has, or naming step ``index`` or a later one.
    """
    problems: list[str] = []

    def parse(at: str, leaf: Any) -> Any:
        if not isinstance(leaf, str) or not leaf.startswith(_REFERENCE_PREFIX):
            return leaf
        match = _REFERENCE.fullmatch(leaf)
        if match is None:
            problems.append(
                f"{at}: {leaf!r} is not a reference; write "
                "$steps.<step>.<path>, <step> being a step's index or id, e.g. "
                "$steps.0.sketch.name"
            )
            return leaf
        name = match[1]
        if name.isdecimal():
            step = int(name)
            what = f"step {step}"
        elif name in ids:
            step = ids[name]
            what = f"step {name!r} (step {step})"
        else:
            listed = ", ".join(ids) or "none (give a step an id to use one)"
            problems.append(
                f"{at}: {leaf!r} names step {name!r}, but no step has that id; "
                f"the ids are: {listed}"
            )
            return leaf
        if step >= index:
            problems.append(
                f"{at}: {leaf!r} names {what}, which doesn't run before "
                f"step {index}; a step can use only the replies of the steps "
                "before it"
            )
            return leaf
        return _Reference(leaf, step, tuple(match[2].split(".")), name)

    return _map_leaves(value, where, parse), problems


def _holds_reference(value: Any) -> bool:
    """Whether a parsed argument is, or holds, a :class:`_Reference`."""
    if isinstance(value, dict):
        return any(_holds_reference(item) for item in value.values())
    if isinstance(value, list):
        return any(_holds_reference(item) for item in value)
    return isinstance(value, _Reference)


def _field_list(tool: str, model: type[BaseModel]) -> str:
    """A tool's input fields on one line, required ones first and starred.

    Aliases kept for old callers are left out, as the listed schemas leave
    them out (``schema_compaction``).
    """
    fields = sorted(
        (
            (name, info.is_required())
            for name, info in model.model_fields.items()
            if not _is_alias({"description": info.description or ""})
        ),
        key=lambda field: not field[1],
    )
    named = ", ".join(f"{name}*" if required else name for name, required in fields)
    return f"{tool} takes {named} (* required)"


def _argument_problem(
    index: int, tool: str, fn: Any, arguments: dict[str, Any]
) -> str | None:
    """What a step's tool would refuse in its arguments, with the tool's fields.

    The arguments are checked as the tool's boundary would check them when
    the step runs. A ``$steps`` reference stands in for any value, so the
    field that holds one isn't checked (:func:`input_problems`).

    Args:
        index: The step's index, for the message.
        tool: The step's tool.
        fn: The tool function.
        arguments: The step's arguments, references parsed.

    Returns:
        str | None: The problem, or None when the arguments would do.
    """
    model = input_model(fn)
    if model is None:
        return None
    unknown = [key for key, value in arguments.items() if _holds_reference(value)]
    problem = input_problems(model, arguments, unknown)
    if problem is None:
        return None
    return f"steps.{index} ({tool}): {problem}. {_field_list(tool, model)}"


def _plan_step(
    index: int,
    step: WorkflowStep,
    registry: dict[str, Any],
    ids: dict[str, int],
    rollback: bool,
) -> tuple[_PlannedStep | None, list[str]]:
    """Check one step before any step runs: its tool, document, references and arguments.

    Args:
        index: The step's index.
        step: The step.
        registry: Every registered tool, by name.
        ids: Every step's ``id`` and index.
        rollback: Whether the workflow rolls back on a failure.

    Returns:
        tuple[_PlannedStep | None, list[str]]: The step, ready to run, and
        no problems; or None and the step's problems, each naming the step.
    """
    support = SUPPORT_LEVELS.get(step.tool)
    if step.tool == "execute_workflow":
        return None, [f"steps.{index}: a workflow can't run execute_workflow"]
    if step.tool not in registry or support is None:
        return None, [f"steps.{index}: no tool named {step.tool!r}"]
    if support.level is SupportLevel.PLANNED:
        return None, [f"steps.{index}: {step.tool} is not available yet"]
    fn = registry[step.tool].fn
    arguments, document, problem = _split_document(index, step)
    if problem is None and arguments and not takes_input(fn):
        problem = f"steps.{index}: {step.tool} takes no arguments"
    if problem is None and document is not None and not _takes_document(fn):
        problem = (
            f"steps.{index}: {step.tool} doesn't take document (it doesn't act "
            "on an open document, or picks its own); leave document out, or add "
            "an activate_document step before it"
        )
    if problem is None and rollback and step.tool in _UNTRACKED_STEPS:
        problem = (
            f"steps.{index}: rollback_on_error can't be used with {step.tool}, "
            "which changes the feature tree in a way a rollback can't follow; "
            "run it without rollback_on_error"
        )
    if problem is not None:
        return None, [problem]
    call, problems = _parse_references(
        {"arguments": arguments, "document": document}, f"steps.{index}", index, ids
    )
    if not problems:
        problem = _argument_problem(index, step.tool, fn, call["arguments"])
        problems = [problem] if problem else []
    if problems:
        return None, problems
    return _PlannedStep(step.tool, fn, call, step.id), []


def _problems_message(problems: list[str]) -> str:
    """The ``invalid_input`` message for the problems found before any step ran."""
    if len(problems) == 1:
        return problems[0]
    return f"{len(problems)} problems, so no step ran:\n" + "\n".join(
        f"- {problem}" for problem in problems
    )


def _in_place_save(planned: _PlannedStep) -> tuple[str | None, bool] | None:
    """The save a step makes when it saves its document in place, else None.

    The step's input is read through its tool's input model, as the tool
    reads it, so ``file_path`` is the one the tool would use.

    Returns:
        tuple[str | None, bool] | None: The step's ``document`` (None: the
        active one) and its ``overwrite_modified_references``. None for a
        step that isn't a save, saves to a new path, or holds a ``$steps``
        reference (what it saves isn't known before it runs).
    """
    if planned.tool not in _SAVE_TOOLS or _holds_reference(planned.call):
        return None
    model = input_model(planned.fn)
    assert model is not None  # every save tool takes an input model
    # Checked when the step was planned, so it validates.
    save = model.model_validate(planned.call["arguments"])
    if getattr(save, "file_path", None):
        return None
    confirmed = bool(getattr(save, "overwrite_modified_references", False))
    return planned.call["document"], confirmed


def _ends_save_run(planned: _PlannedStep, document: str | None) -> bool:
    """Whether a step between two saves of ``document`` keeps both saves.

    See :data:`_ENDS_REPEATED_SAVES`. A step that names another document
    makes it the active one, so a later save that names none would save
    that one; one that names the saves' own document changes nothing.
    """
    if planned.tool in _ENDS_REPEATED_SAVES or not _takes_document(planned.fn):
        return True
    if planned.tool in _SAVE_TOOLS and _in_place_save(planned) is None:
        return True
    named = planned.call["document"]
    return named is not None and named != document


def _repeated_saves(plan: list[_PlannedStep]) -> dict[int, int]:
    """The save steps ``skip_repeated_saves`` skips, each with the step that saves for it.

    A step that saves in place is skipped when a later step makes the same
    save (:func:`_in_place_save`) and no step between them ends the run
    (:func:`_ends_save_run`). Decided before any step runs.

    Returns:
        dict[int, int]: Each skipped step's index, and the index of the last
        save of its run: the one that runs.
    """
    next_save: dict[int, int] = {}
    for index, planned in enumerate(plan):
        save = _in_place_save(planned)
        if save is None:
            continue
        for later in range(index + 1, len(plan)):
            if _in_place_save(plan[later]) == save:
                next_save[index] = later
                break
            if _ends_save_run(plan[later], save[0]):
                break
    skipped: dict[int, int] = {}
    for index in sorted(next_save, reverse=True):
        saver = next_save[index]
        skipped[index] = skipped.get(saver, saver)
    return skipped


def _skipped_reply(saved_by: int) -> dict[str, Any]:
    """The reply of a save step ``skip_repeated_saves`` skipped."""
    return {
        "status": _SKIPPED,
        "message": (
            f"Not saved here: step {saved_by} saves this document again "
            "(skip_repeated_saves)"
        ),
        "saved_by_step": saved_by,
    }


def _contents(value: Any) -> str:
    """What a reference found where its path stopped, for its message."""
    if isinstance(value, dict):
        return f"its keys are: {', '.join(map(str, value)) or 'none'}"
    if isinstance(value, list):
        return f"it is a list of {len(value)} items, numbered from 0"
    return f"it is {value!r}, not an object or a list"


def _look_up(
    reference: _Reference, replies: list[dict[str, Any]]
) -> tuple[Any, str | None]:
    """The value a reference names, or why there is none.

    A path whose last part is a point name (:data:`_ENTITY_POINTS`) after a
    string names that point of the entity the string is the id of:
    ``"<id>.<point>"``. Any other part after a string names nothing.
    """
    value: Any = replies[reference.step]
    last = len(reference.path) - 1
    for depth, part in enumerate(reference.path):
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdecimal() and int(part) < len(value):
            value = value[int(part)]
        elif isinstance(value, str) and depth == last and part in _ENTITY_POINTS:
            return f"{value}.{part}", None
        else:
            at = ".".join(("$steps", reference.name, *reference.path[:depth]))
            return None, (
                f"{reference.text!r} names {part!r}, which {at} doesn't have; "
                + _contents(value)
            )
    return value, None


def _resolve_references(
    value: Any, where: str, replies: list[dict[str, Any]]
) -> tuple[Any, str | None]:
    """``value`` with each reference replaced by what it names.

    Returns:
        tuple[Any, str | None]: The resolved value, and the references that
        name nothing (None when all resolved).
    """
    problems: list[str] = []

    def resolve(at: str, leaf: Any) -> Any:
        if not isinstance(leaf, _Reference):
            return leaf
        found, problem = _look_up(leaf, replies)
        if problem is not None:
            problems.append(f"{at}: {problem}")
        return found

    resolved = _map_leaves(value, where, resolve)
    return resolved, "; ".join(problems) or None


def _named_steps(value: Any) -> list[int]:
    """The indices of the steps a parsed call's references name."""
    named: list[int] = []

    def note(_at: str, leaf: Any) -> Any:
        if isinstance(leaf, _Reference):
            named.append(leaf.step)
        return leaf

    _map_leaves(value, "", note)
    return named


def _entity_run(
    plan: list[_PlannedStep], start: int, replies: list[dict[str, Any]]
) -> list[tuple[str, dict[str, Any]]]:
    """The run of sketch-entity steps from ``start`` to draw as one operation.

    It is the consecutive steps of the tools ``draw_entity_steps`` draws
    (:data:`ENTITY_STEP_TOOLS`) that have no ``document`` and whose
    references all name steps before ``start``, each as ``(tool,
    arguments)``, references resolved against ``replies``. A step that names
    a step inside the run ends it, and so does one whose reference names
    nothing (it runs on its own, which fails it as before).

    Args:
        plan: The workflow's steps.
        start: The index of the run's first step.
        replies: The replies of the steps before ``start``.

    Returns:
        list[tuple[str, dict[str, Any]]]: The run, empty when the step at
        ``start`` can't start one.
    """
    run: list[tuple[str, dict[str, Any]]] = []
    for index in range(start, len(plan)):
        planned = plan[index]
        if (
            planned.tool not in ENTITY_STEP_TOOLS
            or planned.call["document"] is not None
            or any(step >= start for step in _named_steps(planned.call))
        ):
            break
        call, problem = _resolve_references(planned.call, f"steps.{index}", replies)
        if problem is not None:
            break
        run.append((planned.tool, call["arguments"]))
    return run


async def _run_step(
    index: int, planned: _PlannedStep, replies: list[dict[str, Any]]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run one step, its references resolved against the earlier ``replies``.

    Returns:
        tuple[dict[str, Any], dict[str, Any]]: The tool's reply, or an
        ``invalid_input`` error reply when a reference names nothing; and the
        arguments it ran with.
    """
    call, problem = _resolve_references(planned.call, f"steps.{index}", replies)
    document = call["document"]
    if problem is None and not isinstance(document, str | None):
        problem = (
            f"steps.{index}.document: {planned.call['document'].text!r} is "
            f"{document!r}, not the name of a document"
        )
    if problem is not None:
        failed = error_payload(
            f"Invalid input: {problem}",
            Classification(INVALID_INPUT, _REFERENCE_HINT),
            0.0,
        )
        return failed, call["arguments"]
    keywords = {} if document is None else {"document": document}
    reply: dict[str, Any]
    if takes_input(planned.fn):
        reply = await planned.fn(call["arguments"], **keywords)
    else:
        reply = await planned.fn(**keywords)
    return reply, call["arguments"]


def _inline_asked(arguments: dict[str, Any]) -> bool | None:
    """An ``export_image`` step's own ``inline``, or None when it doesn't set one."""
    image = ExportImageInput.model_validate(arguments)
    return image.inline if "inline" in image.model_fields_set else None


#: Checks a summary keeps whole wherever they sit in a reply (its top level
#: or one object down): a step's own proof that it did what it said.
#: ``export_stl``'s ``export.mesh_check`` was dropped, so the Dipper saw no
#: triangle count or volume ratio in its batch of STL exports.
_CHECK_BLOCKS = frozenset({"measured_change", "mesh_check", "file_check"})


def _is_measure(value: Any) -> bool:
    """Whether ``value`` is a measurement: a value or a point, with its ``units``.

    ``{value, units}`` (extra scalars beside them, as in ``mass_at_density``,
    stay) or ``{x, y, z, units}``, all scalars. ``get_mass_properties`` gives
    its volume, surface area, mass and centre of mass this way inside
    ``mass_properties``, and a summary step kept only ``principal_axes:
    null`` of it (MMPLA Lid, 2026-12-06). Its ``moments_of_inertia``
    (``Ixx`` ... ``Iyz`` with units) is neither, so a summary leaves out its
    six long numbers: the main ones are what a workflow checks (MMPLA Base,
    2026-12-15).
    """
    return (
        isinstance(value, dict)
        and "units" in value
        and ("value" in value or {"x", "y", "z"} <= value.keys())
        and all(isinstance(item, _SCALARS) for item in value.values())
    )


def _small_facts(mapping: dict[str, Any]) -> dict[str, Any]:
    """A reply's (or one of its objects') scalars, measurements and check blocks."""
    return {
        key: value
        for key, value in mapping.items()
        if isinstance(value, _SCALARS)
        or (key in _CHECK_BLOCKS and isinstance(value, dict))
        or _is_measure(value)
    }


#: The answer of a read step whose small facts leave it out (a list, or an
#: object inside one of the reply's objects): dotted paths in its reply that
#: a summary keeps whole, at the same paths, so a step's summary still holds
#: what it was run for (a list step gave only its count). A path the reply
#: lacks is left out. A read step not listed keeps its answer in its small
#: facts or its message (get_mass_properties, measure_entities,
#: get_model_info, the clearance and thickness checks, volume_by_plane,
#: list_drawing_views). The long lists come 50 at a time.
_ANSWERS: dict[str, tuple[str, ...]] = {
    "verify_model": ("checks", "measured.bounding_box_mm"),
    "get_dimension": ("dimension",),
    "list_features": ("features",),
    "list_bodies": ("data.bodies",),
    "list_configurations": ("configurations",),
    "list_components": ("components",),
    "list_model_dimensions": ("data",),
    "list_equations": ("data.equations",),
    "list_open_documents": ("documents",),
    "list_save_bodies": ("features",),
    "list_references": ("data.references", "data.missing", "data.unreachable"),
    "list_available_materials": ("data",),
    "get_custom_properties": ("data.properties",),
    "get_feature_definition": ("data.parameters", "data.dimensions"),
    "get_selected_entities": ("entities",),
    "get_sketch": ("sketch",),
    "query_geometry": ("data.faces", "data.edges"),
    "cross_section": ("data.regions", "data.loops"),
    "check_interference": ("data.top_pairs",),
    "enclosed_volume": ("data.cavities",),
}


def _keep_path(summary: dict[str, Any], reply: dict[str, Any], path: str) -> None:
    """Put the value at dotted ``path`` in ``reply`` into ``summary``, at that path.

    The summary's objects on the way are copied, never changed in place: a
    check block in a summary is the reply's own object.
    """
    *parents, last = path.split(".")
    source: Any = reply
    for key in parents:
        source = source.get(key) if isinstance(source, dict) else None
    if not isinstance(source, dict) or last not in source:
        return
    target = summary
    for key in parents:
        inner = target.get(key)
        target[key] = dict(inner) if isinstance(inner, dict) else {}
        target = target[key]
    target[last] = source[last]


#: The key under which every ``delete_feature`` step's dependents are listed,
#: as one warning (``dependents_warning``), in the workflow's ``warnings``.
_DELETIONS = "\0delete_feature dependents"


def _deleted_with_dependents(
    tool: str, reply: dict[str, Any]
) -> tuple[str, list[str]] | None:
    """A ``delete_feature`` step's feature and the dependents that went with it."""
    dependents = reply.get("dependents")
    if tool != "delete_feature" or not isinstance(dependents, list) or not dependents:
        return None
    name = (reply.get("data") or {}).get("deleted")
    return str(name), [str(d) for d in dependents]


def _summary(
    entry: dict[str, Any],
    reply: dict[str, Any],
    warning: str | None = None,
    answer: tuple[str, ...] = (),
) -> dict[str, Any]:
    """A successful step's entry with its reply's small facts and its own warning.

    The scalars of each object in the reply are kept too (``data``, or a
    tool's own key such as ``extrusion``), so the name of what a step made
    is still there: ``extrusion.name``, ``fillet.name``; so are the check
    blocks (:data:`_CHECK_BLOCKS`), and the ``answer`` paths of a read step
    (:data:`_ANSWERS`), whole. The reply's warning is replaced by
    ``warning``, the step's own (None: left out), since its tool's
    support-level warning is listed once in the workflow's ``warnings``.
    """
    facts = {
        key: value
        for key, value in _small_facts(reply).items()
        if key not in entry and key != "warning"
    }
    if warning:
        facts["warning"] = warning
    objects = {
        key: small
        for key, value in reply.items()
        if key not in entry and key not in facts and isinstance(value, dict)
        for small in [_small_facts(value)]
        if small
    }
    summary = {**entry, **facts, **objects}
    for path in answer:
        _keep_path(summary, reply, path)
    return summary


def _image_summary(
    entry: dict[str, Any], reply: dict[str, Any], warning: str | None = None
) -> dict[str, Any]:
    """An ``export_image`` step's summary: its file and its check's verdict.

    Its reply gives the path and the picture's size in ``data`` and again in
    ``file_check``, with the view's axes and zoom: about 250 tokens a step,
    ``inline: false`` or not (GlauCO session, 2026-12-19). The summary keeps
    the file, whether it is a good picture and its size in pixels, once: the
    message names the file, so ``file_check`` repeats its path only when it
    differs (a relative path made absolute). ``detail: "full"`` and
    ``$steps`` references still have the whole reply.
    """
    check = reply["file_check"]
    path = check.get("file_path")
    verdict: dict[str, Any] = {"format_ok": check.get("format_ok")}
    if not str(entry.get("message") or "").endswith(str(path)):
        verdict["file_path"] = path
    if check.get("width") and check.get("height"):
        verdict["size_px"] = f"{check['width']}x{check['height']}"
    summary = {
        **entry,
        "file_check": verdict,
        "execution_time": reply.get("execution_time"),
    }
    if warning:
        summary["warning"] = warning
    return summary


#: Tools whose summary is their own (:func:`_summary` for the rest).
_SUMMARIES = {"export_image": _image_summary}


def _warning_parts(tool: str, warning: Any) -> list[str]:
    """A step's warning, split into its own and its tool's support-level one.

    The boundary joins a tool's own warning, its support level's and a
    shared-document notice into one string; the level's repeats on every
    step of that tool, so it is listed once on its own.
    """
    if not isinstance(warning, str) or not warning:
        return []
    level = SUPPORT_LEVELS[tool].warning()
    if level is None or level not in warning:
        return [warning]
    before, _, after = warning.partition(level)
    return [part for part in (before.strip(), level, after.strip()) if part]


class TemplateInput(CompatInput):
    """Input schema for template operations.

    Attributes:
        base_file (str | None): The base file value.
        include_custom_properties (bool): The include custom properties value.
        include_features (list[str]): The include features value.
        include_materials (bool): The include materials value.
        metadata (dict[str, Any]): The metadata value.
        output_path (str | None): The output path value.
        source_model (str | None): The source model value.
        template_name (str): The template name value.
        template_type (str): The template type value.
    """

    template_type: str = Field(description="Type of template (part, assembly, drawing)")
    template_name: str = Field(description="Name for the template")
    base_file: str | None = Field(
        default=None, description="Base file to create template from"
    )
    source_model: str | None = Field(default=None, description="Source model alias")
    output_path: str | None = Field(default=None, description="Output path alias")
    include_custom_properties: bool = Field(
        default=False, description="Include custom properties alias"
    )
    include_materials: bool = Field(
        default=False, description="Include materials alias"
    )
    include_features: list[str] = Field(
        default_factory=list, description="Include features alias"
    )
    metadata: dict[str, Any] = Field(
        default={}, description="Template metadata and properties"
    )


async def register_automation_tools(
    mcp: FastMCP, adapter: SolidWorksAdapter, config: dict[str, Any]
) -> int:
    """Register automation tools with FastMCP.

    Registers comprehensive automation tools for SolidWorks workflow orchestration including
    VBA generation, macro recording, batch processing, and template management.

    Args:
        mcp (FastMCP): The mcp value.
        adapter (SolidWorksAdapter): Adapter instance used for the operation.
        config (dict[str, Any]): Configuration values for the operation.

    Returns:
        int: The computed numeric result.
    """
    mcp = with_tool_boundary(mcp, adapter)
    tool_count = 0

    @mcp.tool()
    async def generate_vba_code(input_data: GenerateVBAInput) -> dict[str, Any]:
        """Write a VBA macro skeleton for an operation you describe: the SolidWorks connection, the active document and optional error handling, with the operation itself left as a TODO.

        Use it as a starting point for a custom macro. For a working macro for a
        specific feature, use a `generate_vba_*` tool (extrusion, revolve, mates,
        drawing views, batch export). The macro comes back as text for the SolidWorks
        VBA editor; `execute_macro` runs only binary .swp files. Read-only. Nothing runs
        in SolidWorks. Returns: `vba_code` with `code`, `operation`, `target_document`,
        `style`, `lines_of_code` and `includes_error_handling`.

        Args:
            input_data: The macro to write. Nothing is required: give
                `operation_description` (it also names the Sub) and
                `target_document`; `include_error_handling` and `code_style` have
                defaults.

        Returns:
            dict[str, Any]: The macro text.
        """
        if hasattr(adapter, "generate_vba_code"):
            result = await adapter.generate_vba_code(input_data.model_dump())
            require_success(result, "Failed to generate VBA code")
            return {
                "status": "success",
                "message": f"Generated VBA code for: {input_data.operation_description}",
                "data": result.data,
                "execution_time": result.execution_time,
            }

        # Build a VBA code skeleton from the operation description. This
        # is real, usable output (a labelled template), not a stand-in
        # for a SolidWorks operation that was supposed to run.
        sample_vba = f"""
' Generated VBA code for: {input_data.operation_description}
' Target: {input_data.target_document}
' Generated by: SolidWorks MCP Server

Option Explicit

Sub {(input_data.operation_description or "").replace(" ", "_")}()
Dim swApp As SldWorks.SldWorks
Dim swModel As SldWorks.ModelDoc2

{("On Error GoTo ErrorHandler" if input_data.include_error_handling else "")}

' Connect to SolidWorks
Set swApp = Application.SldWorks
Set swModel = swApp.ActiveDoc

If swModel Is Nothing Then
    MsgBox "No active document found"
    Exit Sub
End If

' Main operation code would go here
' TODO: Implement specific operation

MsgBox "Operation completed successfully"
Exit Sub

{("ErrorHandler:" if input_data.include_error_handling else "")}
{('    MsgBox "Error: " & Err.Description' if input_data.include_error_handling else "")}
{("    Resume Next" if input_data.include_error_handling else "")}

End Sub
"""

        return {
            "status": "success",
            "message": f"Generated VBA code for: {input_data.operation_description}",
            "vba_code": {
                "code": sample_vba.strip(),
                "operation": input_data.operation_description,
                "target_document": input_data.target_document,
                "style": input_data.code_style,
                "lines_of_code": len(sample_vba.strip().split("\n")),
                "includes_error_handling": input_data.include_error_handling,
            },
        }

    @mcp.tool(name="automation_start_macro_recording")
    async def start_macro_recording(input_data: RecordMacroInput) -> dict[str, Any]:
        """Start SolidWorks' macro recorder (the automation family's copy of `start_macro_recording`).

        Not available yet: no adapter implements it, so every call returns an error with
        `error_type: "not_supported"`. It is planned for a future release. Recording is
        done in SolidWorks today (Tools > Macro > Record). Changes: once available,
        starts a recording session. Returns: once available, the session details under
        `data`.

        Args:
            input_data: The recording. Nothing is required: `macro_name`,
                `output_file`, `recording_mode` and the capture switches have
                defaults.

        Returns:
            dict[str, Any]: The session, or a `not_supported` error.
        """
        require_capability(
            adapter,
            "start_macro_recording",
            "Active adapter does not support start_macro_recording; "
            f"no recording of {input_data.macro_name} was started.",
        )
        result = await adapter.start_macro_recording(input_data.model_dump())
        require_success(result, "Failed to start macro recording")
        return {
            "status": "success",
            "message": f"Started recording macro: {input_data.macro_name}",
            "data": result.data,
            "execution_time": result.execution_time,
        }

    @mcp.tool(name="automation_stop_macro_recording")
    async def stop_macro_recording(input_data: dict[str, Any]) -> dict[str, Any]:
        """Stop a macro recording and save it (the automation family's copy of `stop_macro_recording`).

        Not available yet: no adapter implements it, so every call returns an error with
        `error_type: "not_supported"`. It is planned for a future release. Recording is
        done in SolidWorks today (Tools > Macro > Stop). Changes: once available, ends
        the session and writes the macro file. Returns: once available, the saved
        macro's details.

        Args:
            input_data: A mapping; nothing in it is used yet.

        Returns:
            dict[str, Any]: A `not_supported` error.
        """
        raise UnsupportedOperationError(
            "No adapter capability exists for stopping a macro "
            "recording; this tool never started a real recording "
            "session, so there is nothing to stop or save."
        )

    @mcp.tool()
    async def batch_process_files(input_data: BatchProcessInput) -> dict[str, Any]:
        """Run one operation (rebuild, save as, export or property update) on every matching file in a folder.

        Not available yet: no adapter implements it, so every call returns an error with
        `error_type: "not_supported"`. It is planned for a future release. To export
        several files today, open each with `open_model` and use `export_step`.
        Changes: once available, opens, changes and saves each file. Returns: once available, a per-file result under `data`.

        Args:
            input_data: The batch. `source_directory` is required; `operation_type`,
                `file_pattern`, `target_format` and `recursive` have defaults.

        Returns:
            dict[str, Any]: The results, or a `not_supported` error.
        """
        require_capability(
            adapter,
            "batch_process_files",
            "Active adapter does not support batch_process_files; no "
            f"files in {input_data.source_directory} were processed.",
        )
        result = await adapter.batch_process_files(input_data.model_dump())
        require_success(result, "Batch processing failed")
        return {
            "status": "success",
            "message": f"Batch {input_data.operation_type} completed",
            "data": result.data,
            "execution_time": result.execution_time,
        }

    @mcp.tool()
    async def manage_design_table(input_data: DesignTableInput) -> dict[str, Any]:
        """Create, read or update a design table (an Excel sheet that drives a model's configurations).

        Not available yet: no adapter implements it, so every call returns an error with
        `error_type: "not_supported"`. It is planned for a future release. To list a
        model's configurations today, use `list_configurations`. Changes: once
        available, inserts or edits the design table and its configurations. Returns:
        once available, the table's state under `data`.

        Args:
            input_data: The design table. Nothing is required: give `model_path`,
                `operation` and `excel_file`; `parameters`, `configurations` and the
                auto-update switches have defaults.

        Returns:
            dict[str, Any]: The result, or a `not_supported` error.
        """
        require_capability(
            adapter,
            "manage_design_table",
            "Active adapter does not support manage_design_table; no "
            f"{input_data.table_type} operation was performed.",
        )
        result = await adapter.manage_design_table(input_data.model_dump())
        require_success(result, "Design table management failed")
        return {
            "status": "success",
            "message": f"Design table {input_data.table_type} completed",
            "data": result.data,
            "execution_time": result.execution_time,
        }

    async def _feature_names() -> list[str] | None:
        """The active document's feature tree, or None when it can't be read."""
        listed = await adapter.list_features(include_suppressed=True)
        if not listed.is_success:
            return None
        return [str(f.get("name")) for f in listed.data or [] if f.get("name")]

    async def _document() -> str | None:
        """The active document's title or path, or None without one."""
        info = await adapter.get_model_info()
        if not info.is_success or not isinstance(info.data, dict):
            return None
        return str(info.data.get("title") or info.data.get("path") or "") or None

    async def _roll_back(
        checkpoint: list[str] | None, document: str | None
    ) -> dict[str, Any]:
        """Delete what the steps added since ``checkpoint``, newest first."""
        if document is None:
            return {
                "done": False,
                "reason": "no document was open at the start, so there is nothing to roll back to",
            }
        if checkpoint is None:
            return {
                "done": False,
                "reason": "the feature tree couldn't be read at the start, so nothing was deleted",
            }
        if await _document() != document:
            return {
                "done": False,
                "reason": (
                    f"the active document is no longer {document!r}; the steps "
                    "opened or created another, so nothing was deleted"
                ),
            }
        await adapter.exit_sketch()  # a sketch left open would block deletes
        deleted: list[str] = []
        for _ in range(MAX_WORKFLOW_STEPS):
            names = await _feature_names() or []
            added = [n for n in names if n not in checkpoint]
            if not added:
                break
            gone = await adapter.delete_feature(added[-1], True)
            if not gone.is_success:
                return {
                    "done": False,
                    "deleted": deleted,
                    "left": added,
                    "reason": f"SolidWorks would not delete {added[-1]}: {gone.error}",
                }
            removed = (gone.data or {}).get("removed_features") or [added[-1]]
            deleted += [n for n in removed if n not in deleted]
        return {"done": True, "deleted": deleted}

    @mcp.tool()
    async def execute_workflow(
        input_data: WorkflowInput, ctx: Context | None = None
    ) -> dict[str, Any]:
        """Run a list of tool steps in order in one call, stopping at the first that fails.

        Use it for a sequence you already know, e.g. sketch, draw, exit, extrude. A
        step is `{"tool": "add_circle", "arguments": {...}}` or `{"add_circle":
        {...}}`; `arguments` are the tool's own fields, with no `input_data`
        wrapper. A step's `document` runs it on another open document.
        `"$steps.<i>.<path>"` takes a value from step i's reply (i: its index or
        `id`), e.g. `"$steps.3.fillet.name"`. Every step's arguments are checked
        before any step runs. At most 200 steps; split more into calls. With
        `rollback_on_error`, a failing step makes it delete the features and
        sketches the earlier steps added. The last `export_image` picture comes
        back in the reply. Needs: whatever the steps need. Changes: whatever
        the steps change. Returns: `steps` (each one's `status`, `message`, own
        `warning`, small facts and a read step's answer; with `detail:
        "full"`, its whole `result`), `completed`, `warnings` (each once, with
        its steps) and `execution_time`; on a failure, an error whose `data`
        has those (the failed step in full), `failed_step` and `rolled_back`.

        Args:
            input_data: The workflow. `steps` (1 to 200) is required;
                `workflow_name`, `rollback_on_error` (off),
                `skip_repeated_saves` (off) and `detail` ("summary") have
                defaults.
            ctx: The MCP request: progress before each step (once before a
                run of sketch-entity steps drawn together), and the pictures
                go back only to a call that came over MCP.

        Returns:
            dict[str, Any]: Each step's result.
        """
        started = time.perf_counter()
        input_data = normalize_input(input_data, WorkflowInput)
        if len(input_data.steps) > MAX_WORKFLOW_STEPS:
            raise InvalidInputError(too_many_steps(len(input_data.steps)))
        # Every registered tool, listed or not: tool groups only trim what the
        # client lists, so a step may use a tool whose group is off.
        registry = {tool.name: tool for tool in await mcp.local_provider.list_tools()}
        ids = _step_ids(input_data.steps)
        plan: list[_PlannedStep] = []
        problems: list[str] = []
        for index, step in enumerate(input_data.steps):
            planned_step, found = _plan_step(
                index, step, registry, ids, input_data.rollback_on_error
            )
            problems += found
            if planned_step is not None:
                plan.append(planned_step)
        if problems:
            raise InvalidInputError(_problems_message(problems))
        # Each skipped save step, and the step that saves its document later.
        repeats = _repeated_saves(plan) if input_data.skip_repeated_saves else {}

        name = input_data.workflow_name
        document = await _document() if input_data.rollback_on_error else None
        checkpoint = (
            await _feature_names()
            if input_data.rollback_on_error and document
            else None
        )
        done: list[dict[str, Any]] = []
        # Every step's whole reply, for references, whatever `detail` says.
        replies: list[dict[str, Any]] = []
        seen_warnings: dict[str, list[int]] = {}
        deletions: list[tuple[str, list[str]]] = []

        def listed_warnings() -> list[dict[str, Any]]:
            return [
                {
                    "warning": (
                        dependents_warning(deletions) if text == _DELETIONS else text
                    ),
                    "steps": steps,
                }
                for text, steps in seen_warnings.items()
            ]

        # The pictures to send back (only over MCP): every export_image step
        # that set inline true, and the last one unless it set inline false.
        # Each is (step index, picture, note), read as its step ends.
        asked_pictures: list[tuple[int, Any, str | None]] = []
        last_picture: tuple[int, Any, str | None] | None = None

        total = len(plan)
        # The step the last progress notice was sent before (-1: none yet).
        # MCP wants each notice's progress above the one before it; a run
        # that drew nothing hands its first step to that step's own tool with
        # no work in between, so that step goes on the run's notice.
        reported = -1

        async def report(index: int, message: str) -> None:
            """Report progress before step ``index`` (or a run from it), once."""
            nonlocal reported
            if ctx is None or index == reported:
                return
            reported = index
            # Progress resets an MCP client's idle timeout, and the await
            # lets a cancel from the client land between steps.
            await ctx.report_progress(progress=index, total=total, message=message)

        async def record(
            index: int, reply: dict[str, Any], arguments: dict[str, Any]
        ) -> None:
            """Keep step ``index``'s reply: its entry, its warnings and its picture.

            Args:
                index: The step's index.
                reply: Its reply, as its tool gave it.
                arguments: The arguments it ran with, references resolved.

            Raises:
                ToolOperationError: The step failed; the workflow stops there,
                    after the rollback when ``rollback_on_error`` asks for one.
            """
            nonlocal last_picture
            planned = plan[index]
            replies.append(reply)
            parts = _warning_parts(planned.tool, reply.get("warning"))
            gone = _deleted_with_dependents(planned.tool, reply)
            if gone is not None:
                # Said once for every delete, under _DELETIONS (the Dipper's
                # 19 planes gave 19 near-identical warnings).
                said = dependents_warning([gone])
                parts = [part for part in parts if part != said]
                deletions.append(gone)
                seen_warnings.setdefault(_DELETIONS, []).append(index)
            for part in dict.fromkeys(parts):
                seen_warnings.setdefault(part, []).append(index)
            level = SUPPORT_LEVELS[planned.tool].warning()
            own = " ".join(part for part in parts if part != level) or None
            entry: dict[str, Any] = {"index": index}
            if planned.id is not None:
                entry["id"] = planned.id
            entry.update(
                tool=planned.tool,
                status=reply.get("status"),
                message=reply.get("message"),
            )
            failed = reply.get("status") == "error"
            # A skipped save ran nothing: no document was made active.
            skipped = reply.get("status") == _SKIPPED
            if failed or input_data.detail == "full":
                entry["result"] = reply
            elif planned.tool in _SUMMARIES:
                entry = _SUMMARIES[planned.tool](entry, reply, own)
            else:
                entry = _summary(entry, reply, own, _ANSWERS.get(planned.tool, ()))
            done.append(entry)
            summaries.finish_step(
                keeps_solids=skipped or planned.tool in _KEEPS_SOLIDS,
                valid=not failed and (skipped or planned.call["document"] is None),
            )
            if failed:
                data: dict[str, Any] = {
                    "steps": done,
                    "completed": index,
                    "failed_step": index,
                    "rolled_back": (
                        await _roll_back(checkpoint, document)
                        if input_data.rollback_on_error
                        else None
                    ),
                    "warnings": listed_warnings(),
                }
                # Saves left to a step that never ran (or is this one).
                unmade = sorted(i for i, by in repeats.items() if i < index <= by)
                if unmade:
                    data["skipped_saves"] = unmade
                raise ToolOperationError(
                    f"Workflow '{name}' stopped at step {index + 1} of "
                    f"{total} ({planned.tool}): {reply.get('message')}",
                    data=data,
                    # The failed step's own error_type and hint, rather than a
                    # new classification of this workflow message.
                    classification=Classification(
                        str(reply.get("error_type") or OPERATION_FAILED),
                        str(reply.get("hint") or ""),
                    ),
                )
            if ctx is not None and planned.tool == "export_image":
                asked = _inline_asked(arguments)
                shot = (
                    (index, *reply_picture(reply["file_check"]))
                    if asked is not False
                    else None
                )
                if shot is not None and asked:
                    asked_pictures.append(shot)
                last_picture = shot

        index = 0
        # Whether the step at `index` runs through its own tool: the run before
        # it drew fewer steps than it had, the last a success (the step gives
        # model coordinates, or input its tool refuses). Runs resume after it.
        alone = False
        # A feature's after summary stands for the next feature's before while
        # only steps that can't change a solid ran between (_KEEPS_SOLIDS),
        # within this call alone: the user may edit the part between calls.
        with reusing_summaries() as summaries:
            while index < total:
                planned = plan[index]
                if limits.client_gone():
                    raise ToolOperationError(
                        f"Workflow '{name}' stopped before step {index + 1} of "
                        f"{total} ({planned.tool}): the MCP client disconnected, "
                        "so nothing would read the result.",
                        data={
                            "steps": done,
                            "completed": index,
                            "failed_step": None,
                            "warnings": listed_warnings(),
                        },
                    )
                if index in repeats:
                    # A later step makes this save: nothing runs here.
                    await record(index, _skipped_reply(repeats[index]), {})
                    index += 1
                    alone = False
                    continue
                # Consecutive sketch-entity steps drawn in one SolidWorks
                # operation pay one settle gap, not one each (1,433 gaps in
                # the speed sample).
                run = [] if alone else _entity_run(plan, index, replies)
                if len(run) > 1:
                    await report(
                        index,
                        f"Steps {index + 1}-{index + len(run)} of {total}: "
                        "sketch entities",
                    )
                    drawn = await draw_entity_steps(adapter, run)
                    for offset, reply in enumerate(drawn):
                        await record(index + offset, reply, run[offset][1])
                    index += len(drawn)
                    alone = len(drawn) < len(run)
                    continue
                alone = False
                await report(index, f"Step {index + 1} of {total}: {planned.tool}")
                # Not on another document: the summary is the active one's.
                summaries.start_step(offer=planned.call["document"] is None)
                reply, arguments = await _run_step(index, planned, replies)
                await record(index, reply, arguments)
                index += 1
        # No progress notice after the last step: the reply says the same, and
        # a notice that lands after it is one the client no longer expects.
        sent = list(asked_pictures)
        if last_picture is not None and last_picture not in sent:
            sent.append(last_picture)
        for index, _picture, note in sent:
            if note is not None:
                seen_warnings.setdefault(note, []).append(index)
        message = f"Workflow '{name}' ran all {len(done)} steps"
        if repeats:
            message += f", skipping {len(repeats)} repeated save(s)"
        return with_content(
            {
                "status": "success",
                "message": message,
                "steps": done,
                "completed": len(done),
                "warnings": listed_warnings(),
                "execution_time": time.perf_counter() - started,
            },
            *(picture for _, picture, _ in sent if picture is not None),
        )

    @mcp.tool()
    async def create_template(input_data: TemplateInput) -> dict[str, Any]:
        """Create a part, assembly or drawing template file (.prtdot, .asmdot, .drwdot) with standard settings.

        Not available yet: no adapter implements it, so every call returns an error with
        `error_type: "not_supported"`. It is planned for a future release. To capture an
        existing model's settings, `extract_template` is also not available yet.
        Changes: once available, writes the template file. Returns: once available, the
        template's path and settings under `data`.

        Args:
            input_data: The template. `template_type` and `template_name` are
                required; `source_model`, `output_path` and the include switches have
                defaults.

        Returns:
            dict[str, Any]: The template, or a `not_supported` error.
        """
        require_capability(
            adapter,
            "create_template",
            "Active adapter does not support create_template; no "
            f"{input_data.template_type} template "
            f"'{input_data.template_name}' was created.",
        )
        result = await adapter.create_template(input_data.model_dump())
        require_success(result, "Template creation failed")
        return {
            "status": "success",
            "message": f"Created {input_data.template_type} template: {input_data.template_name}",
            "data": result.data,
            "execution_time": result.execution_time,
        }

    @mcp.tool()
    async def optimize_performance(input_data: dict[str, Any]) -> dict[str, Any]:
        """Review SolidWorks' performance settings and apply faster ones.

        Not available yet: no adapter implements it, so every call returns an error with
        `error_type: "not_supported"`. It is planned for a future release. Changes: once
        available, SolidWorks system options. Returns: once available, the settings
        changed under `data`.

        Args:
            input_data: A mapping of optimisation options; none is required.

        Returns:
            dict[str, Any]: The changes, or a `not_supported` error.
        """
        require_capability(
            adapter,
            "optimize_performance",
            "Active adapter does not support optimize_performance; "
            "no settings were analyzed or changed.",
        )
        result = await adapter.optimize_performance(input_data)
        require_success(result, "Performance optimization failed")
        return {
            "status": "success",
            "message": "Performance optimization completed",
            "data": result.data,
            "execution_time": result.execution_time,
        }

    tool_count = 8  # Number of tools registered
    return tool_count


class PerformanceOptimizationInput(CompatInput):
    """Input schema for performance optimization.

    Attributes:
        optimization_type (str): The optimization type value.
        parameters (dict[str, Any]): The parameters value.
        target_metric (str): The target metric value.
    """

    optimization_type: str = Field(description="Type of optimization to perform")
    target_metric: str = Field(default="speed", description="Target performance metric")
    parameters: dict[str, Any] = Field(
        default={}, description="Optimization parameters"
    )
