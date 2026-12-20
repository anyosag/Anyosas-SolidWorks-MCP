"""PyWin32 SolidWorks adapter for Windows COM integration.

This adapter uses pywin32 to communicate with SolidWorks via COM, providing real
SolidWorks automation capabilities on Windows platforms.
"""

import asyncio
import os
import platform
import re
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from types import SimpleNamespace
from typing import Any, TypeVar, cast

from ..exceptions import SolidWorksMCPError
from . import sw_type_info
from .base import (
    AdapterHealth,
    AdapterResult,
    AdapterResultStatus,
    SolidWorksAdapter,
)
from .solidworks import (
    SolidWorksAnalysisMixin,
    SolidWorksBodiesMixin,
    SolidWorksDocumentationMixin,
    SolidWorksDrawingStandardMixin,
    SolidWorksFeaturesMixin,
    SolidWorksIOMixin,
    SolidWorksSelectionMixin,
    SolidWorksSketchMixin,
    bitmap,
    feature_editing,
    feature_pane,
    limits,
    raw_dispatch,
    saving,
    stl_settings,
    view_matrix,
    view_orientation,
    visibility,
    zoom_box,
)
from .solidworks.appearance import SolidWorksAppearanceMixin
from .solidworks.automation_signal import AutomationSignal
from .solidworks.com_utils import clear_selection
from .solidworks.component_replace import SolidWorksComponentReplaceMixin
from .solidworks.configurations import SolidWorksConfigurationsMixin
from .solidworks.dialogs import (
    DialogInfo,
    DialogWatchdog,
    low_memory_dialog,
    read_accessible,
)
from .solidworks.equations import SolidWorksEquationsMixin
from .solidworks.features import _null_callout, _select_feature_by_name
from .solidworks.file_ledger import FileLedger, ledger_path
from .solidworks.helix import SolidWorksHelixMixin
from .solidworks.holes import SolidWorksHolesMixin
from .solidworks.importing import SolidWorksImportMixin
from .solidworks.instances import (
    AUTO,
    PINNED,
    Census,
    InstanceChoice,
    InstanceUnavailable,
    SolidWorksProcesses,
    exited_message,
    instance_choice,
    pinned_message,
)
from .solidworks.io import activate_doc, model_size_mm
from .solidworks.loaded_documents import SolidWorksLoadedDocumentsMixin
from .solidworks.reference_geometry import SolidWorksReferenceGeometryMixin
from .solidworks.save_bodies import SolidWorksSaveBodiesMixin
from .solidworks.sessions import (
    SessionRegister,
    session_directory,
    shared_document_notice,
)
from .solidworks.threads import SolidWorksThreadsMixin
from .solidworks.window import (
    MinimizeKeeper,
    SolidWorksWindow,
    drop_keeper,
    keeper_for,
)

try:
    import pythoncom
    import pywintypes
    import win32com.client
    from win32com.client import dynamic as _dynamic_module

    PYWIN32_AVAILABLE = True
except ImportError:
    # Keep names defined for tests that patch module attributes on non-Windows CI.
    pythoncom = SimpleNamespace()
    pywintypes = SimpleNamespace(com_error=Exception)
    win32com = SimpleNamespace(client=SimpleNamespace())
    _dynamic_module = SimpleNamespace(Dispatch=lambda *_a, **_kw: None)
    PYWIN32_AVAILABLE = False


def _dynamic_dispatch(arg: Any) -> Any:
    """Forward to ``win32com.client.dynamic.Dispatch`` via the imported
    module reference. Forces late binding so VARIANT pass-by-ref params
    used by ``OpenDoc6`` keep working even when the makepy ``gen_py``
    wrapper is loaded.

    Tests that need to stub dispatch should monkeypatch
    ``win32com.client.dynamic.Dispatch`` directly — the monkeypatch
    propagates through this module reference because Python modules
    are singletons.
    """
    return _dynamic_module.Dispatch(arg)


from loguru import logger  # noqa: E402

T = TypeVar("T")


def _byref_long(initial: int = 0) -> Any:
    """Return a ``VT_BYREF | VT_I4`` VARIANT for a SolidWorks ByRef Long
    out-parameter.

    pywin32 late binding will not marshal a plain Python ``int`` into a
    ``ByRef Long`` argument - the call fails with ``DISP_E_TYPEMISMATCH``
    (``0x80020005``). ``RunMacro2``'s trailing ``nRetval`` needs the same
    treatment as ``OpenDoc6``'s ``errors``/``warnings`` (issue #91).

    Falls back to ``initial`` (a plain int) when pywin32 is unavailable so
    the mock/CI test path keeps working.
    """
    variant_ctor = getattr(getattr(win32com, "client", None), "VARIANT", None)
    if not callable(variant_ctor):
        return initial
    return variant_ctor(
        int(getattr(pythoncom, "VT_BYREF", 0)) | int(getattr(pythoncom, "VT_I4", 0)),
        initial,
    )


# OLE2 / Compound File Binary Format magic. A real (SW-authored) ``.swp`` is a
# compound file; a hand-written text macro is not.
_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

# swRunMacroError_e - the code RunMacro2 writes into its ByRef error out-param.
# Not exposed in the SW type library, transcribed from swconst. Lets a failure
# say "22 (Invalidindex)" instead of a bare int.
_SW_RUN_MACRO_ERROR = {
    0: "NoError",
    1: "InvalidArg",
    2: "MacrosAreDisabled",
    3: "NotInDesignMode",
    4: "OnlyCodeModules",
    5: "OutOfMemory",
    6: "InvalidProcname",
    7: "InvalidPropertyType",
    8: "SuborfuncExpected",
    9: "BadParmCount",
    10: "BadVarType",
    11: "UserInterrupt",
    12: "Exception",
    13: "Overflow",
    14: "TypeMismatch",
    15: "ParmNotOptional",
    16: "UnknownLcid",
    17: "Busy",
    18: "ConnectionTerminated",
    19: "CallRejected",
    20: "CallFailed",
    21: "Zombied",
    22: "Invalidindex",
    23: "NoPermission",
    24: "Reverted",
    25: "TooManyOpenFiles",
    26: "DiskError",
    27: "CantSave",
    28: "OpenFileFailed",
}


def _headless_requested() -> bool:
    """True when ``SOLIDWORKS_MCP_HEADLESS`` asks the SW window to stay hidden.

    Off by default - a normal MCP session keeps the SolidWorks window visible.
    The live test suite sets it so ``connect()`` does not re-show the window on
    every per-test reconnect (each show/hide is a full window relayout).
    """
    return os.getenv("SOLIDWORKS_MCP_HEADLESS", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


# Operations that open, create, close or switch documents. SolidWorks rebuilds
# its UI (document window, CommandManager tabs, task panes) for each of these,
# so they get the longer settle pause.
_DOCUMENT_OPERATIONS = frozenset(
    {
        "activate_document",
        "close_leftover_documents",
        "close_model",
        "create_assembly",
        "create_drawing",
        "create_part",
        "create_technical_drawing",
        "edit_save_bodies",
        "import_for_insert",
        "import_model",
        "insert_part",
        "open_model",
        "pack_and_go_assembly",
        # Loads the new file and makes the assembly active again.
        "replace_component",
        "resplit_bodies",
        "save_body_as_part",
        "standard_drawing_views",
    }
)
# Defaults in seconds; override with the environment variables below.
_DEFAULT_COM_SETTLE_SECONDS = 0.25
_DEFAULT_DOC_SETTLE_SECONDS = 1.0


def _settle_seconds(variable: str, default: float) -> float:
    """Read a non-negative settle pause from the environment."""
    try:
        return max(0.0, float(os.getenv(variable, default)))
    except ValueError:
        return default


#: Operations that only read. They start no SolidWorks UI work, so they don't
#: open a settle gap of their own (they still wait out an earlier operation's
#: gap). Anything that rebuilds, selects, redraws or changes a document must
#: stay off this list.
_READ_ONLY_OPERATIONS = frozenset(
    {
        "body_clearance",
        "cross_section",
        "enclosed_volume",
        "get_application_info",
        "get_appearance",
        "get_custom_properties",
        "get_dimension",
        "get_feature_definition",
        "get_material",
        "get_model_geometry_summary",
        "get_model_info",
        "get_model_update_stamp",
        "get_open_sketch_axes",
        "get_sketch",
        "list_assembly_parts",
        "list_available_materials",
        "list_bodies",
        "list_components",
        "list_configurations",
        "list_drawing_views",
        "list_equations",
        "list_features",
        "list_loaded_documents",
        "list_model_dimensions",
        "list_open_documents",
        "list_references",
        "plane_axes",
        "volume_by_plane",
    }
)


def _settle_pause(operation_name: str) -> float:
    """The settle gap an operation needs after it, in seconds."""
    if operation_name in _DOCUMENT_OPERATIONS:
        return _settle_seconds(
            "SOLIDWORKS_MCP_DOC_SETTLE_SECONDS", _DEFAULT_DOC_SETTLE_SECONDS
        )
    return _settle_seconds(
        "SOLIDWORKS_MCP_COM_SETTLE_SECONDS", _DEFAULT_COM_SETTLE_SECONDS
    )


def _settle_mode() -> str:
    """``"gap"`` (the default) or ``"after"``, from ``SOLIDWORKS_MCP_SETTLE_MODE``.

    ``after`` restores the original behaviour - a fixed sleep after every
    operation - should the gap mode ever prove less safe on a live session.
    """
    mode = os.getenv("SOLIDWORKS_MCP_SETTLE_MODE", "gap").strip().lower()
    return "after" if mode == "after" else "gap"


def _settle_after(operation_name: str) -> None:
    """Pause after a COM operation so SolidWorks can finish its UI work.

    SolidWorks does part of each operation's work later, in its idle loop
    (CommandManager/task-pane refresh). Firing the next call while that is in
    progress re-enters it, and SolidWorks 2026 crashed there repeatedly under
    back-to-back API calls (COM pitfall #26). A human never drives it that
    fast. Tunable via ``SOLIDWORKS_MCP_COM_SETTLE_SECONDS`` (every operation)
    and ``SOLIDWORKS_MCP_DOC_SETTLE_SECONDS`` (document open/create/close).

    Used in ``SOLIDWORKS_MCP_SETTLE_MODE=after``; the default gap mode is
    :class:`_ComPacer`.

    Args:
        operation_name: The ``_handle_com_operation`` name just completed.
    """
    pause = _settle_pause(operation_name)
    if pause > 0:
        time.sleep(pause)


#: Options for every export (``SaveAs2``/``SaveAs3`` to another format):
#: swSaveAsOptions_Silent (1) | swSaveAsOptions_Copy (2), from the SW 2026
#: constants type library. The exports used to pass 2 believing it was
#: Silent; 2 is Copy, so they could still show dialogs.
_EXPORT_OPTIONS = saving.SAVE_SILENT | saving.SAVE_COPY

#: ``swDocumentTypes_e`` values an STL export reports, by name.
_STL_DOCUMENT_TYPES = {1: "part", 2: "assembly"}

_FALSY = {"0", "false", "no", "off"}
_DEFAULT_DIALOG_TIMEOUT_SECONDS = 5.0

#: HRESULTs a call gets from a SolidWorks that has exited: RPC_E_DISCONNECTED,
#: RPC_S_SERVER_UNAVAILABLE and RPC_S_CALL_FAILED.
_SOLIDWORKS_GONE = frozenset({-2147417848, -2147023174, -2147023170})

#: ``RPC_E_DISCONNECTED``: "The object invoked has disconnected from its
#: clients." With SolidWorks still running, a proxy of an object now gone.
_RPC_E_DISCONNECTED = -2147417848
#: The HRESULT in a ``COM error in <op>: (-2147417848, ...)`` message.
_HRESULT_TEXT = re.compile(r"\((-\d{9,10}),")

# What _ComSessionCoordinator.reconnect found.
_RECONNECTED = "reconnected"
_SAME_SOLIDWORKS = "same"
_NOT_RUNNING = "not_running"
_NOT_READY = "not_ready"


#: Operations that pick the document to work on, or only list documents.
#: They run whatever SolidWorks has active; every other operation is refused
#: when the active document changed since this session's last call (see
#: ``PyWin32Adapter._active_document_switched``).
_DOCUMENT_CHOOSING_OPERATIONS = frozenset(
    {
        "activate_document",
        "check_active_document",
        "close_leftover_documents",
        "close_model",
        "create_assembly",
        "create_drawing",
        "create_part",
        "create_technical_drawing",
        "get_application_info",
        # Opens a new document; into the active one is "import_for_insert".
        "import_model",
        "list_loaded_documents",
        "list_open_documents",
        # Work on files on disk, not on the active document.
        "list_references",
        "move_document",
        "open_model",
        # Puts the user's application settings back after an export; it must
        # run even when someone switched documents during the export.
        "restore_stl_options",
    }
)


#: Operations that build or change features. What they leave selected changes
#: what the next call acts on: ``add_chamfer`` left its chamfer face selected,
#: and the next STL export wrote only that face (Lid build, SolidWorks 2026
#: SP4.1). So the outermost one clears the selection as it ends, whether it
#: succeeded or not (``_handle_com_operation``). Not here: the tools whose job
#: is to leave a selection (``select_edges``, ``select_face_edges``,
#: ``select_feature``), sketch tools, and ``exit_sketch``, whose sketch stays
#: selected for a ``create_extrusion`` given no sketch name.
_SELECTION_CLEARING_OPERATIONS = frozenset(
    {
        "add_chamfer",
        "add_fillet",
        "add_mate",
        "combine_bodies",
        "create_axis",
        "create_axis_through",
        "create_cut_extrude",
        "create_extrusion",
        "create_helix",
        "create_loft",
        "create_plane_through",
        "create_reference_plane",
        "create_reference_point",
        "create_revolve",
        "create_sweep",
        "delete_feature",
        "delete_keep_body",
        "edit_feature",
        "edit_save_bodies",
        "insert_component",
        "insert_part",
        "make_mating_negative",
        "mirror_feature",
        "move_copy_body",
        "pattern_circular",
        "pattern_linear",
        "replace_component",
        "resplit_bodies",
        "save_body_as_part",
        "split_body",
        "suppress_feature",
    }
)


def _hresult_of(error: BaseException | None) -> int | None:
    """The HRESULT of a ``com_error`` (``None`` for anything else)."""
    if not isinstance(error, pywintypes.com_error):
        return None
    code = error.args[0] if error.args else None
    return code if isinstance(code, int) else None


def _keep_minimized_enabled() -> bool:
    """Whether a minimized SolidWorks is kept minimized through operations.

    On unless ``SOLIDWORKS_MCP_KEEP_MINIMIZED`` is ``0``/``false``/``no``/``off``.
    """
    value = os.getenv("SOLIDWORKS_MCP_KEEP_MINIMIZED", "1").strip().lower()
    return value not in _FALSY


def _block_activation_enabled() -> bool:
    """Whether operations stop SolidWorks activating itself while minimized.

    On unless ``SOLIDWORKS_MCP_BLOCK_ACTIVATION`` is ``0``/``false``/``no``/``off``.
    """
    value = os.getenv("SOLIDWORKS_MCP_BLOCK_ACTIVATION", "1").strip().lower()
    return value not in _FALSY


def _dialog_timeout_seconds() -> float:
    """Seconds a SolidWorks dialog may block an operation before it is cancelled.

    ``SOLIDWORKS_MCP_DIALOG_TIMEOUT_SECONDS`` (default 5); ``0`` turns the
    dialog watchdog off.
    """
    return _settle_seconds(
        "SOLIDWORKS_MCP_DIALOG_TIMEOUT_SECONDS", _DEFAULT_DIALOG_TIMEOUT_SECONDS
    )


class _ComPacer:
    """Keep the settle gap between SolidWorks operations, and only that.

    The protection against pitfall #26 is the *gap* between one operation
    ending and the next one starting. Sleeping right after each operation
    gives that gap, but the reply then waits for it even though the agent
    takes seconds to send the next call. The pacer records when the last
    operation ended and sleeps, before the next one, only for what is left
    of its gap. Back-to-back operations (inside one tool, a batch, or a
    script) get exactly the gap they got before; an agent's next call
    usually waits for nothing.

    Read-only operations (``_READ_ONLY_OPERATIONS``) wait out the gap like
    any other, but don't open a new one.

    One pacer serves the process: a server drives one SolidWorks (another
    server, on another SolidWorks, has its own).
    """

    def __init__(self) -> None:
        self._last_end: float | None = None
        self._gap = 0.0

    def wait(self) -> None:
        """Sleep until the last operation's gap has passed."""
        if self._last_end is None:
            return
        remaining = self._gap - (time.monotonic() - self._last_end)
        if remaining > 0:
            time.sleep(remaining)

    def mark(self, operation_name: str) -> None:
        """Record that ``operation_name`` just ended (successful or not)."""
        if operation_name in _READ_ONLY_OPERATIONS:
            return
        self._gap = _settle_pause(operation_name)
        self._last_end = time.monotonic()

    def reset(self) -> None:
        """Forget the last operation (tests, reconnects)."""
        self._last_end = None
        self._gap = 0.0


_PACER = _ComPacer()


#: The phases of one COM operation, in the order they run: the settle gap it
#: waits (``pace``); the checks before the call (SolidWorks gone, active
#: document switched, SolidWorks busy, the window and dialog watchdog set
#: up); the timed closure (its ``execution_time``); and what runs after it
#: (selection cleared, active document read, window put back, dialogs, a
#: failed call's probe).
TIMING_PHASES = ("pace", "pre_checks", "closure", "post_checks")


@dataclass
class _OperationTotals:
    """One operation name's share of a tool call's time."""

    count: int = 0
    closure_s: float = 0.0
    total_s: float = 0.0


class CallTiming:
    """Where one tool call's server time went, summed over its COM operations.

    ``tools/tool_boundary.py`` opens one for each tool call (:func:`timed_call`).
    Each outermost ``_handle_com_operation`` adds its phases
    (:data:`TIMING_PHASES`), and the gap the pacer waits before an adapter
    method (``pace_before_com``) counts as ``pace``. A tool call made inside
    another (a workflow's step) adds its totals to the outer one when it
    ends. Plain Python, on the thread that runs the tool: no COM calls.

    Attributes:
        tool: The tool being timed.
        parent: The tool call this one runs inside, if any.
        phases: Seconds spent in each phase.
        operations: Each operation name's count and seconds.
    """

    def __init__(self, tool: str, parent: "CallTiming | None" = None) -> None:
        self.tool = tool
        self.parent = parent
        self.phases = dict.fromkeys(TIMING_PHASES, 0.0)
        self.operations: dict[str, _OperationTotals] = {}

    def add_operation(self, name: str, phases: dict[str, float]) -> None:
        """Count one COM operation and the seconds it spent in each phase."""
        totals = self.operations.setdefault(name, _OperationTotals())
        totals.count += 1
        totals.closure_s += phases["closure"]
        totals.total_s += sum(phases.values())
        for phase, seconds in phases.items():
            self.phases[phase] += seconds

    def add_pace(self, seconds: float) -> None:
        """Count a settle gap waited outside any operation."""
        self.phases["pace"] += seconds

    def absorb(self, inner: "CallTiming") -> None:
        """Add the totals of a tool call that ran inside this one."""
        for phase, seconds in inner.phases.items():
            self.phases[phase] += seconds
        for name, theirs in inner.operations.items():
            totals = self.operations.setdefault(name, _OperationTotals())
            totals.count += theirs.count
            totals.closure_s += theirs.closure_s
            totals.total_s += theirs.total_s

    def _by_time(self) -> list[tuple[str, _OperationTotals]]:
        """The operations, the ones that took longest first."""
        return sorted(self.operations.items(), key=lambda item: -item[1].total_s)

    def breakdown(self, server_s: float) -> dict[str, Any]:
        """The ``timing`` a reply carries when ``SOLIDWORKS_MCP_TIMING=1``.

        Args:
            server_s: The tool call's whole time in the server.

        Returns:
            dict[str, Any]: ``server_s``, ``com_operations``, each phase's
            seconds as ``<phase>_s``, ``other_s`` (the server time outside
            every phase: the tool's own Python, file reads) and
            ``operations``, each name's ``count``, ``closure_s`` and
            ``total_s``. ``pace_s`` also holds the gaps waited before
            adapter methods, which no operation's ``total_s`` has.
        """
        spent = sum(self.phases.values())
        return {
            "server_s": round(server_s, 3),
            "com_operations": sum(t.count for t in self.operations.values()),
            **{f"{phase}_s": round(s, 3) for phase, s in self.phases.items()},
            "other_s": round(max(0.0, server_s - spent), 3),
            "operations": {
                name: {
                    "count": totals.count,
                    "closure_s": round(totals.closure_s, 3),
                    "total_s": round(totals.total_s, 3),
                }
                for name, totals in self._by_time()
            },
        }

    def summary(self, server_s: float) -> str:
        """The one line the server log gets for this tool call.

        Args:
            server_s: The tool call's whole time in the server.

        Returns:
            str: e.g. ``Timing export_stl: 2.913 s; pace 0.750, pre_checks
            0.004, closure 0.812, post_checks 0.010, other 1.337 s; 4 COM
            operations: export_file x1 0.940 s, ...``.
        """
        where = f" (in {self.parent.tool})" if self.parent is not None else ""
        spent = sum(self.phases.values())
        phases = ", ".join(f"{phase} {s:.3f}" for phase, s in self.phases.items())
        count = sum(t.count for t in self.operations.values())
        listed = ", ".join(
            f"{name} x{totals.count} {totals.total_s:.3f} s"
            for name, totals in self._by_time()
        )
        return (
            f"Timing {self.tool}{where}: {server_s:.3f} s; {phases}, other "
            f"{max(0.0, server_s - spent):.3f} s; {count} COM operations"
            + (f": {listed}" if listed else "")
        )


#: The tool call being timed, as the boundary opened it (None outside one).
_CALL_TIMING: ContextVar[CallTiming | None] = ContextVar(
    "solidworks_mcp_call_timing", default=None
)


@contextmanager
def timed_call(tool: str) -> Iterator[CallTiming]:
    """Time one tool call: the COM operations it runs add their phases here.

    Opened inside another (a workflow's step), it adds its totals to the
    outer call's as it ends.

    Args:
        tool: The tool's name, for the log line.

    Yields:
        CallTiming: The call's timing, filled in as it runs.
    """
    parent = _CALL_TIMING.get()
    timing = CallTiming(tool, parent)
    token = _CALL_TIMING.set(timing)
    try:
        yield timing
    finally:
        _CALL_TIMING.reset(token)
        if parent is not None:
            parent.absorb(timing)


class _PhaseClock:
    """Times the phases of one COM operation as it moves through them."""

    def __init__(self) -> None:
        self.phases = dict.fromkeys(TIMING_PHASES, 0.0)
        self._phase = TIMING_PHASES[0]
        self._since = time.perf_counter()

    def enter(self, phase: str) -> None:
        """End the current phase and start ``phase`` (the same one: restart it)."""
        now = time.perf_counter()
        self.phases[self._phase] += now - self._since
        self._phase, self._since = phase, now

    def stop(self) -> None:
        """End the current phase."""
        self.enter(self._phase)


def _run_macro_error_name(code: Any) -> str:
    """Render a swRunMacroError_e code as ``"<n> (<Name>)"`` when known."""
    try:
        code_int = int(code)
    except (TypeError, ValueError):
        return str(code)
    name = _SW_RUN_MACRO_ERROR.get(code_int)
    return f"{code_int} ({name})" if name else str(code_int)


def _parse_vb_module_name(macro_path: str) -> str:
    """Resolve the VB module name ``RunMacro2`` needs for a macro file.

    ``RunMacro2(path, ModuleName, ProcedureName, ...)`` fails with
    ``swRunMacroError_Invalidindex`` (22) when ``ModuleName`` does not match a
    module in the project, so the guess matters:

    - A real ``.swp`` authored by SOLIDWORKS is an OLE compound file. Its
      plaintext ``PROJECT`` stream carries ``Module=<name>``, and SW names that
      module ``<stem>1`` (``sample_macro`` -> ``sample_macro1``) - the file stem
      is the wrong guess. Read the real name out of the raw bytes.
    - A hand-written text macro carries ``Attribute VB_Name = "..."``.
    - Otherwise fall back to the file stem, then ``"SolidWorksMacro"`` (the name
      the macro recorder uses).

    Args:
        macro_path (str): The macro path value.

    Returns:
        str: The resulting text value.
    """
    try:
        with open(macro_path, "rb") as fh:
            raw = fh.read()
    except OSError:
        raw = b""

    if raw[:8] == _OLE2_MAGIC:
        # PROJECT stream line: Module=<name>  (CRLF-delimited ASCII)
        match = re.search(rb"[\r\n]Module=([^\r\n\x00]{1,255})", raw)
        if match:
            name = match.group(1).decode("latin-1", "replace").strip().strip('"')
            if name:
                return name
    else:
        for line in raw.decode("utf-8", "replace").splitlines():
            line = line.strip()
            if line.lower().startswith("attribute vb_name"):
                # Attribute VB_Name = "SolidWorksMacro"
                _, _, rhs = line.partition("=")
                return rhs.strip().strip('"').strip("'")

    stem = os.path.splitext(os.path.basename(macro_path))[0]
    if stem and not stem.startswith(".") and stem.strip("."):
        return stem
    return "SolidWorksMacro"


class _ComSessionCoordinator:
    """Coordinate COM apartment initialisation and SolidWorks application lifecycle.

    This collaborator is responsible for the low-level mechanics of connecting
    to the SolidWorks COM server: initialising the COM apartment, acquiring the
    ``SldWorks.Application`` object (with retries), waiting for the server to
    become ready, toggling automation preferences, and tearing everything down
    cleanly on disconnect.

    It is instantiated once inside ``PyWin32Adapter.__init__`` and accessed
    via ``self._com_coordinator``.

    Attributes:
        _adapter: Back-reference to the owning ``PyWin32Adapter`` instance.
    """

    def __init__(self, adapter: "PyWin32Adapter") -> None:
        """Store a back-reference to the owning adapter.

        Args:
            adapter: The ``PyWin32Adapter`` instance that created this
                coordinator.  Must remain alive for the full lifetime of the
                coordinator.
        """
        self._adapter = adapter

    def initialize_com_apartment(self) -> None:
        """Initialise the COM apartment via ``pythoncom.CoInitialize``.

        Safe to call multiple times; subsequent calls are no-ops if the
        apartment is already initialised (tracked via
        ``adapter._com_initialized``).

        Side Effects:
            Sets ``adapter._com_initialized`` to ``True`` on first call.
        """
        if self._adapter._com_initialized:
            return
        pythoncom.CoInitialize()
        self._adapter._com_initialized = True
        # SolidWorks COM objects are STA-bound: only this thread may use them.
        self._adapter._com_thread_id = threading.get_ident()

    def uninitialize_com_apartment(self) -> None:
        """Release the COM apartment via ``pythoncom.CoUninitialize``.

        Only called when this coordinator was the one that initialised the
        apartment (``adapter._com_initialized`` is ``True``).  Resets the
        flag afterwards so reconnect attempts work correctly.

        Side Effects:
            Sets ``adapter._com_initialized`` to ``False``.
        """
        if not self._adapter._com_initialized:
            return
        pythoncom.CoUninitialize()
        self._adapter._com_initialized = False
        self._adapter._com_thread_id = None

    async def acquire_solidworks_application(self) -> Any:
        """Acquire a live SolidWorks COM application object with retries.

        Which SolidWorks follows ``SOLIDWORKS_MCP_SOLIDWORKS_PID``
        (``solidworks.instances``): a process id binds that SolidWorks
        (:meth:`acquire_pinned`), ``auto`` one no other MCP server is bound
        to (:meth:`acquire_free`); neither ever starts one. Unset, it
        attempts up to 8 connect-cycles. Each cycle first tries
        ``win32com.client.GetActiveObject("SldWorks.Application")`` to bind to
        a running instance, then falls back to
        ``win32com.client.Dispatch("SldWorks.Application")`` to start one.
        Between cycles the coroutine sleeps 1 second so that a slow
        SolidWorks launch has time to register its COM class.

        Returns:
            Any: The live ``SldWorks.Application`` COM object.

        Raises:
            InstanceUnavailable: The setting's SolidWorks can't be bound.
            SolidWorksMCPError: After all retries are exhausted, wraps the
                last ``pywintypes.com_error`` or raises a generic message
                when the returned object is ``None``.

        Side Effects:
            Sets ``adapter.swApp`` to the acquired COM object.
        """
        adapter = self._adapter
        adapter.swApp = None
        adapter._chosen_pid = 0
        choice = adapter._instance_choice = instance_choice()
        if choice.mode == PINNED:
            return await self.acquire_pinned(choice.pid)
        if choice.mode == AUTO:
            return self.acquire_free()
        last_error: Exception | None = None
        # Force late binding (dynamic.Dispatch) — the gen_py wrapper provides
        # method-name lookup for flag_methods but early-bound dispatches
        # reject VARIANT pass-by-ref params used by OpenDoc6 and friends.
        for _ in range(8):
            try:
                raw = win32com.client.GetActiveObject("SldWorks.Application")
                app = _dynamic_dispatch(raw) if raw is not None else None
                if app is not None:
                    self._adapter.swApp = app
                    return app
            except pywintypes.com_error as active_error:
                last_error = active_error

            try:
                app = _dynamic_dispatch("SldWorks.Application")
                if app is not None:
                    self._adapter.swApp = app
                    return app
            except pywintypes.com_error as dispatch_error:
                last_error = dispatch_error

            await asyncio.sleep(1.0)

        if last_error is not None:
            raise SolidWorksMCPError(str(last_error))
        raise SolidWorksMCPError("SolidWorks COM application instance is None")

    def bind_process(
        self,
        pid: int,
        processes: SolidWorksProcesses | None = None,
        census: Census | None = None,
    ) -> Any:
        """Bind SolidWorks ``pid`` through the ROT (late-bound, like ``swApp``).

        Its own entry, or the shared one when that SolidWorks holds it
        (``SolidWorksProcesses.find``).

        Args:
            pid: Its process id.
            processes: The ROT access to use (the adapter's when omitted).
            census: What was found already (taken now when omitted).

        Returns:
            Any: The application object, or ``None`` when it can't be
            reached or binding failed.
        """
        adapter = self._adapter
        processes = processes or adapter._solidworks_processes()
        raw = adapter._attempt(lambda: processes.find(pid, census))
        return (
            adapter._attempt(lambda: _dynamic_dispatch(raw))
            if raw is not None
            else None
        )

    def _bound(self, app: Any, pid: int) -> Any:
        """Make ``app``, SolidWorks process ``pid``, the connected one."""
        self._adapter.swApp = app
        self._adapter._chosen_pid = pid
        return app

    async def acquire_pinned(self, pid: int) -> Any:
        """Bind SolidWorks process ``pid`` (``SOLIDWORKS_MCP_SOLIDWORKS_PID=<pid>``).

        A process still starting gets up to 8 tries a second apart to
        register. One that isn't running or isn't SolidWorks fails at once,
        and so does one that has no entry of its own while another SolidWorks
        holds the shared entry: that won't change until the other closes.
        Never starts one.

        Raises:
            InstanceUnavailable: It isn't running, isn't SolidWorks, or can't
                be reached.
        """
        adapter = self._adapter
        processes = adapter._solidworks_processes()
        census = Census(None, {}, [])
        for _ in range(8):
            census = adapter._attempt(lambda: processes.census(target=pid)) or census
            app = self.bind_process(pid, processes, census)
            if app is not None:
                return self._bound(app, pid)
            held_elsewhere = census.holder not in (0, pid)
            if held_elsewhere or census.not_solidworks(pid) or not processes.alive(pid):
                break
            await asyncio.sleep(1.0)
        raise InstanceUnavailable(pinned_message(pid, census, processes.alive(pid)))

    def acquire_free(self) -> Any:
        """Bind a running SolidWorks no other MCP server is bound to (``auto``).

        The pick is recorded in this server's session file before anything
        else can pick (``SolidWorksProcesses.claim_free``); a SolidWorks that
        then can't be bound is let go again. Never starts one.

        Raises:
            InstanceUnavailable: None is free, or the one picked went away.
        """
        adapter = self._adapter
        processes = adapter._solidworks_processes()
        pid = processes.claim_free()
        app = self.bind_process(pid, processes)
        if app is None:
            adapter._sessions.forget()
            raise InstanceUnavailable(
                "Not connected to SolidWorks: SOLIDWORKS_MCP_SOLIDWORKS_PID=auto "
                f"picked SolidWorks process {pid}, and it could not be bound (it "
                "may be closing). Retry in a few seconds."
            )
        return self._bound(app, pid)

    async def wait_for_server_ready(self, app: Any) -> None:
        """Poll until the SolidWorks COM server is responsive.

        Reads ``app.RevisionNumber`` up to 10 times with 0.5-second pauses
        between attempts.  This guards against race conditions when SolidWorks
        is still loading after the COM object is first obtained.

        Args:
            app: The ``SldWorks.Application`` COM object returned by
                :meth:`acquire_solidworks_application`.

        Raises:
            SolidWorksMCPError: If the server does not respond within
                10 × 0.5 s = 5 seconds.
        """
        if not hasattr(app, "RevisionNumber"):
            return

        for _ in range(10):
            revision = self._adapter._attempt(
                lambda: self._adapter._get_attr_or_call(app, "RevisionNumber"),
                default=None,
            )
            if revision is not None:
                return
            await asyncio.sleep(0.5)

        raise SolidWorksMCPError(
            "SolidWorks COM server did not become ready in time. "
            "Confirm SolidWorks is fully launched and dismiss any startup dialogs."
        )

    @staticmethod
    def set_automation_preferences(app: Any, *, interactive: bool) -> None:
        """Toggle the SolidWorks warning and question dialog preferences.

        Sets user preference toggles 150 and 149 to suppress (or restore)
        popup dialogs during automated workflows. Also manages the
        sketch-dimension input toggles so sketch dimensions do not require the
        interactive Modify confirmation while automation is active.

        Verified against the SolidWorks 2026 constants type library, the
        relevant sketch-dimension toggles are:

        * ``swInputDimValOnCreate`` = 10
        * ``swSketchAcceptNumericInput`` = 372
        * ``swSketchCreateDimensionOnlyWhenEntered`` = 520
        * ``swScaleSketchOnFirstDimension`` = 642

        These stay disabled for the full automation session instead of being
        toggled around individual dimension calls, because once SolidWorks
        enters the modal approval flow, extra COM cleanup chatter tends to make
        recovery less reliable.

        Should be called with ``interactive=False`` immediately after
        connecting and ``interactive=True`` before disconnecting.

        Args:
            app: The live ``SldWorks.Application`` COM object.
            interactive: When ``False``, dialogs are suppressed for
                unattended operation.  When ``True``, normal interactive
                behaviour is restored.
        """
        app.SetUserPreferenceToggle(150, interactive)
        app.SetUserPreferenceToggle(149, interactive)
        if not interactive:
            app.SetUserPreferenceToggle(10, False)
            app.SetUserPreferenceToggle(372, False)
            app.SetUserPreferenceToggle(520, False)
            app.SetUserPreferenceToggle(642, False)

    @staticmethod
    def show_window(app: Any, window: SolidWorksWindow | None) -> None:
        """Show SolidWorks only when it is hidden (hide it when headless).

        Setting ``Visible = True`` on a window that is already shown can
        restore it from minimized, so a visible or minimized window is left
        alone. Without a window handle, ``app.Visible`` is read instead.

        Args:
            app: The live ``SldWorks.Application`` COM object.
            window: Its frame window, when the handle could be read.
        """
        if _headless_requested():
            app.Visible = False
            return
        if window is not None and window.available:
            hidden = window.state() == "hidden"
        else:
            hidden = not getattr(app, "Visible", False)
        if hidden:
            app.Visible = True

    async def connect(self) -> None:
        """Orchestrate the full SolidWorks connection sequence.

        Performs in order:

        1. Initialise the COM apartment.
        2. Acquire the ``SldWorks.Application`` COM object (with retries).
        3. Wait for the server to become ready.
        4. Find the frame window (``IFrame.GetHWnd``), and show it only if it
           is hidden (hidden instead when ``SOLIDWORKS_MCP_HEADLESS`` is set).
        5. Suppress interactive dialogs for automation.
        6. Minimize the window again if it was minimized before connecting.
        7. Write the SolidWorks it is bound to in the session file, where an
           ``auto`` server elsewhere looks for a free one.

        On any failure the adapter state is cleaned up (``swApp`` set to
        ``None``, COM apartment uninitialised, session file deleted) before
        re-raising. A failure because of ``SOLIDWORKS_MCP_SOLIDWORKS_PID`` is
        kept for the replies of later calls (``connection_problem``).

        Raises:
            SolidWorksMCPError: Wraps any underlying COM or timeout error.
        """
        adapter = self._adapter
        try:
            self.initialize_com_apartment()
            app = await self.acquire_solidworks_application()
            adapter._attempt(
                lambda: sw_type_info.flag_methods(app, "ISldWorks"), default=0
            )
            await self.wait_for_server_ready(app)
            window = adapter._attach_window(app)
            self.prepare_session(app, window)
            window_pid = window.process_id() if window else 0
            adapter._sw_process_id = window_pid or adapter._chosen_pid
            adapter._solidworks_lost = False
            adapter._connect_problem = None
            adapter._record_binding()
            logger.info(
                "Bound to SolidWorks process {} ({})",
                adapter._sw_process_id or "unknown",
                adapter._instance_choice.setting(),
            )
        except Exception as exc:
            adapter.swApp = None
            self.uninitialize_com_apartment()
            adapter._sessions.forget()
            adapter._connect_problem = (
                str(exc) if isinstance(exc, InstanceUnavailable) else None
            )
            raise SolidWorksMCPError(f"Failed to connect to SolidWorks: {exc}") from exc

    def prepare_session(self, app: Any, window: SolidWorksWindow | None) -> None:
        """Ready a SolidWorks just bound to (by connect or reconnect).

        Lets its frame activate again, shows it only if it is hidden, turns
        off its interactive dialogs, and keeps it minimized if it was.

        Args:
            app: The ``SldWorks.Application`` COM object.
            window: Its frame window (``adapter._window``), when known.
        """
        adapter = self._adapter
        if window is not None:
            # A server that died mid-operation can leave the frame
            # unable to activate; the user couldn't click it up.
            window.allow_activation()
        keeper = adapter._keeper
        was_minimized = adapter._window_is_minimized()
        if keeper is not None:
            if was_minimized:
                keeper.want(True)
            keeper.begin()
        focus = adapter._focus_to_return() if was_minimized else 0
        try:
            self.show_window(app, window)
            self.set_automation_preferences(app, interactive=False)
            adapter._keep_minimized(
                was_minimized or (keeper is not None and keeper.wanted), focus
            )
        finally:
            if keeper is not None:
                keeper.end()

    def running_solidworks(self) -> tuple[Any, int]:
        """The SolidWorks to bind now, without ever starting one.

        ``GetActiveObject`` only finds a running SolidWorks. ``Dispatch``,
        which connect falls back to, would start one, and a user who closed
        SolidWorks doesn't expect it to come back. A server bound by
        ``SOLIDWORKS_MCP_SOLIDWORKS_PID`` (a process id, or ``auto``'s pick)
        looks for that process only: another SolidWorks may be another
        agent's.

        Returns:
            tuple[Any, int]: The application object (``None``: not running)
            and its process id (0 when only its window can tell).
        """
        adapter = self._adapter
        if adapter._instance_choice.shared:
            raw, _ = adapter._attempt_with_error(
                lambda: win32com.client.GetActiveObject("SldWorks.Application")
            )
            app = adapter._attempt(lambda: _dynamic_dispatch(raw)) if raw else None
            return app, 0
        pid = adapter._chosen_pid
        return self.bind_process(pid), pid

    def reconnect(self) -> str:
        """Bind to the SolidWorks running now (:meth:`running_solidworks`).

        Returns:
            str: ``reconnected`` (bound to another SolidWorks), ``same`` (the
            connected SolidWorks is still running), ``not_running`` or
            ``not_ready`` (it doesn't answer yet, or setting it up failed).
        """
        adapter = self._adapter
        app, chosen = self.running_solidworks()
        if app is None:
            return _NOT_RUNNING
        adapter._attempt(lambda: sw_type_info.flag_methods(app, "ISldWorks"), default=0)
        if (
            adapter._attempt(lambda: adapter._get_attr_or_call(app, "RevisionNumber"))
            is None
        ):
            return _NOT_READY
        window = adapter._attach_window(app)
        process_id = (window.process_id() if window else 0) or chosen
        if process_id and process_id == adapter._sw_process_id:
            adapter.swApp = app
            return _SAME_SOLIDWORKS
        _, error = adapter._attempt_with_error(
            lambda: self.prepare_session(app, window)
        )
        if error is not None:
            logger.warning("Setting up the running SolidWorks failed: {}", error)
            return _NOT_READY
        adapter.swApp = app
        adapter._sw_process_id = process_id
        adapter._record_binding()
        return _RECONNECTED

    def recover(self, operation_name: str, *, ran: bool) -> AdapterResult[Any] | None:
        """Reconnect after the connected SolidWorks has exited.

        The operation is never run on the SolidWorks reconnected to: its
        documents are not the ones the caller was working on, and the active
        document there may be the user's.

        Args:
            operation_name: The operation that found SolidWorks gone.
            ran: Whether it ran (and failed) before that was found.

        Returns:
            ``None`` when the connected SolidWorks is still running (go on as
            usual), else the error to return for the operation.
        """
        adapter = self._adapter
        old_window = adapter._window
        outcome = self.reconnect()
        bound = outcome in (_RECONNECTED, _SAME_SOLIDWORKS)
        if not bound:
            adapter._window = None
            adapter._keeper = None
        new_hwnd = adapter._window.hwnd if adapter._window is not None else None
        if old_window is not None and old_window.hwnd != new_hwnd:
            # Its thread would go on polling a window that no longer exists.
            drop_keeper(old_window)
        if outcome == _SAME_SOLIDWORKS:
            adapter._solidworks_lost = False
            return None
        if not adapter._solidworks_lost:
            logger.warning(
                "The SolidWorks this server was connected to has exited ({})",
                operation_name,
            )
        self.forget_documents()
        adapter._solidworks_lost = not bound

        what = f"{operation_name} failed" if ran else f"{operation_name} was not run"
        gone = (
            "The SolidWorks this server was connected to has exited (it was "
            f"closed or crashed), so {what}"
        )
        if outcome == _RECONNECTED:
            logger.info("Reconnected to the running SolidWorks")
            active = self.adopt_active_document()
            working_on = (
                f" Its active document, "
                f"{adapter._document_label(adapter._last_active_document)}, is "
                "the one the next call works on (give `document` to choose "
                "another)."
                if active is not None
                else " No document is open in it."
            )
            error = (
                f"{gone}. The server has reconnected to the SolidWorks running "
                "now; documents that were open before are open in it only if "
                f"they were reopened.{working_on}"
            )
        elif outcome == _NOT_RUNNING and not adapter._instance_choice.shared:
            error = exited_message(gone, adapter._instance_choice, adapter._chosen_pid)
        elif outcome == _NOT_RUNNING:
            error = (
                f"{gone}, and SolidWorks is not running now. Start SolidWorks; "
                "the next call reconnects to it."
            )
        else:
            error = (
                f"{gone}, and the SolidWorks running now is not answering yet "
                "(it may still be starting). Retry in a few seconds."
            )
        return AdapterResult(
            status=AdapterResultStatus.ERROR, error=error, execution_time=0.0
        )

    def forget_documents(self) -> None:
        """Drop the document and sketch handles of a SolidWorks that has exited.

        Every handle into the old process goes: the documents, the sketch and
        its entities, the edge index (edges of a document there), and the
        type info ``raw_dispatch`` shares between wrappers.
        """
        raw_dispatch.forget()
        adapter = self._adapter
        adapter.currentModel = None
        adapter.currentSketch = None
        adapter.currentSketchManager = None
        adapter._last_sketch_name = None
        adapter._opened_sketch = None
        adapter._reset_sketch_entity_registry()
        adapter._edge_index = None
        adapter._last_active_document = None
        adapter._active_document_seen = False

    def adopt_active_document(self) -> Any:
        """Take the SolidWorks' active document, read fresh, as ``currentModel``.

        After a reconnect the old ``currentModel`` is a proxy into the exited
        process. Left as ``None``, the next ``save_as`` answered "No active
        model" although ``list_open_documents`` showed an active document
        (MMPLA, SOLIDWORKS 2026 SP4.1). ``ActiveDoc`` read now is a dispatch
        of the running SolidWorks; it is flagged for its type (CLAUDE.md, COM
        threading invariant 4) and remembered as the active document, so the
        next call isn't refused as ``active_document_changed``.

        Returns:
            Any: The document adopted, or ``None`` when none is open.
        """
        adapter = self._adapter
        app = adapter.swApp
        active = adapter._attempt(lambda: getattr(app, "ActiveDoc", None))
        if active is None:
            return None
        doc_type = adapter._attempt(
            lambda: adapter._get_attr_or_call(active, "GetType")
        )
        if isinstance(doc_type, (int, float)):
            adapter._attempt(
                lambda: sw_type_info.flag_doc(active, int(doc_type)), default=0
            )
        else:
            adapter._attempt(
                lambda: sw_type_info.flag_methods(
                    active, *sw_type_info.DOC_TYPE_TO_INTERFACES[1]
                ),
                default=0,
            )
        adapter.currentModel = active
        adapter._remember_active_document()
        return active

    async def disconnect(self) -> None:
        """Clear session state and release the COM apartment.

        Resets all adapter model/sketch references to ``None`` and always
        uninitialises the COM apartment via ``finally`` so the apartment is
        freed even if the SolidWorks process is already unstable.

        Disconnect deliberately avoids additional UI preference COM calls.
        Real SolidWorks sessions can hit RPC teardown failures when toggles are
        restored during shutdown, so automation-safe preferences are applied on
        connect and left untouched during disconnect.

        Side Effects:
            Sets ``adapter.currentModel``, ``adapter.currentSketch``,
            ``adapter.currentSketchManager``, and ``adapter.swApp`` to
            ``None``.  Clears the sketch entity registry.  Calls
            ``CoUninitialize``.
        """
        try:
            self._adapter.currentModel = None
            self._adapter.currentSketch = None
            self._adapter.currentSketchManager = None
            self._adapter._reset_sketch_entity_registry()
            self._adapter.swApp = None
            signal = getattr(self._adapter, "_automation_signal", None)
            if signal is not None:
                signal.close()
            self._adapter._sw_process_id = 0
            self._adapter._chosen_pid = 0
            self._adapter._connect_problem = None
            self._adapter._solidworks_lost = False
            self._adapter._last_active_document = None
            self._adapter._active_document_seen = False
            if self._adapter._window is not None:
                self._adapter._window.allow_activation()
            self._adapter._window = None
            # The keeper itself stays: it belongs to the window, and other
            # adapters (or a reconnect) share it.
            self._adapter._keeper = None
        finally:
            self.uninitialize_com_apartment()


class _SketchGeometryService:
    """Manage transient sketch-entity storage and provide geometry helpers.

    Maintains a per-sketch registry that maps stable string IDs (e.g.
    ``"Line_1"``, ``"Circle_3"``) to live SolidWorks COM entity objects.  The
    registry is reset each time a new sketch is opened or closed.

    Also provides geometry primitives used by the sketch-dimension pipeline:
    coordinate extraction, segment endpoint reading, shared-vertex detection,
    and smart-dimension placement-point calculation.

    Attributes:
        _adapter: Back-reference to the owning ``PyWin32Adapter`` instance.
    """

    def __init__(self, adapter: "PyWin32Adapter") -> None:
        """Store a back-reference to the owning adapter.

        Args:
            adapter: The ``PyWin32Adapter`` instance that created this
                service.  Provides access to ``_sketch_entities`` and
                ``_sketch_entity_counter``.
        """
        self._adapter = adapter

    def reset_registry(self) -> None:
        """Clear the sketch entity registry and reset the ID counter.

        Should be called at the start of every new sketch (via
        ``adapter._reset_sketch_entity_registry``) so that entity IDs from a
        previous sketch do not bleed into the current session.

        Side Effects:
            Clears ``adapter._sketch_entities`` and sets
            ``adapter._sketch_entity_counter`` to ``0``.
        """
        self._adapter._sketch_entities.clear()
        self._adapter._sketch_entity_centers.clear()
        self._adapter._sketch_entity_counter = 0

    def register_entity(self, prefix: str, entity: Any) -> str:
        """Store a COM entity handle and return a stable string identifier.

        Increments the counter, derives an ID of the form
        ``"<prefix>_<counter>"`` (e.g. ``"Line_3"``), stores the entity in
        ``adapter._sketch_entities``, and returns the ID so callers can
        reference the entity in later dimension or constraint calls.

        Args:
            prefix: Descriptor for the entity type, e.g. ``"Line"``,
                ``"Circle"``, ``"Arc"``, ``"Rectangle"``.
            entity: Live SolidWorks COM entity object returned by the
                ``SketchManager`` create call.

        Returns:
            str: Stable entity ID, e.g. ``"Circle_2"``.

        Example::

            line_id = service.register_entity("Line", sw_line_obj)
            # line_id == "Line_1"
        """
        self._adapter._sketch_entity_counter += 1
        entity_id = f"{prefix}_{self._adapter._sketch_entity_counter}"
        self._adapter._sketch_entities[entity_id] = entity
        return entity_id

    def select_entity(self, entity: Any, append: bool) -> bool:
        """Select a COM entity in the SolidWorks selection manager.

        Tries three COM selection methods in decreasing API version order:
        ``Select4`` (modern), ``Select2`` (legacy), ``Select`` (oldest).  The
        first call that returns a truthy value terminates the search.

        Args:
            entity: Live SolidWorks COM sketch entity object (line, arc,
                circle, etc.).
            append: When ``True``, the entity is added to the existing
                selection set.  When ``False``, existing selections are
                cleared first.

        Returns:
            bool: ``True`` if any of the three select methods succeeded;
            ``False`` if all failed or raised.
        """
        selected = self._adapter._attempt(
            lambda: bool(entity.Select4(append, None)),
            default=False,
        )
        if selected:
            return True

        selected = self._adapter._attempt(
            lambda: bool(entity.Select2(append, 0)),
            default=False,
        )
        if selected:
            return True

        return bool(
            self._adapter._attempt(
                lambda: bool(entity.Select(append)),
                default=False,
            )
        )

    def set_display_dimension_value(self, display_dim: Any, value_mm: float) -> None:
        """Set the numeric value of a display-dimension object.

        Converts the value from millimetres to metres and tries three COM
        paths in order:

        1. ``GetDimension2(0).SetSystemValue3(value_m, 1, None)`` — modern.
        2. ``GetDimension().SetSystemValue2(value_m, 1)`` — legacy.
        3. Direct ``SystemValue`` property assignment — oldest.

        Args:
            display_dim: SolidWorks display-dimension COM object returned by
                ``Extension.AddDimension``.
            value_mm: Desired dimension value in **millimetres**.  Converted
                to metres internally.
        """
        value_m = value_mm / 1000.0
        dimension_obj = self._adapter._attempt(
            lambda: display_dim.GetDimension2(0), default=None
        )
        if dimension_obj is None:
            dimension_obj = self._adapter._attempt(
                lambda: display_dim.GetDimension(), default=None
            )
        if dimension_obj is None:
            dimension_obj = display_dim

        if (
            self._adapter._attempt(
                lambda: dimension_obj.SetSystemValue3(value_m, 1, None), default=None
            )
            is not None
        ):
            return
        if (
            self._adapter._attempt(
                lambda: dimension_obj.SetSystemValue2(value_m, 1), default=None
            )
            is not None
        ):
            return

        if hasattr(dimension_obj, "SystemValue"):
            dimension_obj.SystemValue = value_m

    def point_xyz(self, point_obj: Any) -> tuple[float, float, float] | None:
        """Extract the XYZ coordinates from a SolidWorks point-like COM object.

        Tries two access patterns:

        1. Direct attribute access — ``point_obj.X``, ``point_obj.Y``,
           ``point_obj.Z`` (``IMathPoint``, ``IVertex``).
        2. Method call — ``point_obj.GetCoords()`` returning a sequence of
           at least three numbers.

        All values are in **metres** (SolidWorks internal units).

        Args:
            point_obj: Any COM object that might expose XYZ coordinates.
                ``None`` is accepted and returns ``None`` immediately.

        Returns:
            tuple[float, float, float] | None: ``(x, y, z)`` in metres, or
            ``None`` when no coordinate pattern matches.
        """
        if point_obj is None:
            return None

        if (
            hasattr(point_obj, "X")
            and hasattr(point_obj, "Y")
            and hasattr(point_obj, "Z")
        ):
            x = self._adapter._attempt(lambda: float(point_obj.X), default=None)
            y = self._adapter._attempt(lambda: float(point_obj.Y), default=None)
            z = self._adapter._attempt(lambda: float(point_obj.Z), default=None)
            if x is not None and y is not None and z is not None:
                return (x, y, z)

        coords = self._adapter._attempt(lambda: point_obj.GetCoords(), default=None)
        if isinstance(coords, (list, tuple)) and len(coords) >= 3:
            return (float(coords[0]), float(coords[1]), float(coords[2]))

        return None

    def set_point_xyz(self, point_obj: Any, x: float, y: float, z: float) -> bool:
        """Set coordinates on a SolidWorks point-like COM object.

        Tries ``SetCoords(x, y, z)`` first (modern API), then
        ``SetCoords2(x, y, z)`` (older variant).  All values should be in
        **metres**.

        Args:
            point_obj: COM point object to update, or ``None``.
            x: New X coordinate in metres.
            y: New Y coordinate in metres.
            z: New Z coordinate in metres.

        Returns:
            bool: ``True`` when a setter call succeeded; ``False`` otherwise
            (including when ``point_obj`` is ``None``).
        """
        if point_obj is None:
            return False
        if (
            self._adapter._attempt(lambda: point_obj.SetCoords(x, y, z), default=None)
            is not None
        ):
            return True
        if (
            self._adapter._attempt(lambda: point_obj.SetCoords2(x, y, z), default=None)
            is not None
        ):
            return True
        return False

    def read_segment_endpoints(
        self, entity: Any
    ) -> tuple[tuple[float, float, float], tuple[float, float, float]] | None:
        """Read the start and end coordinates of a sketch line or arc segment.

        Accesses ``entity.GetStartPoint`` and ``entity.GetEndPoint`` (as
        properties, not method calls).  Both must return sequences of at least
        three numeric values.

        Args:
            entity: SolidWorks ``ISketchLine`` or ``ISketchArc`` COM object.

        Returns:
            tuple[tuple, tuple] | None: ``((x1, y1, z1), (x2, y2, z2))`` in
            metres, or ``None`` when the attributes are absent or empty.
        """
        start = self._adapter._attempt(lambda: entity.GetStartPoint, default=None)
        end = self._adapter._attempt(lambda: entity.GetEndPoint, default=None)
        if (
            isinstance(start, tuple)
            and len(start) >= 3
            and isinstance(end, tuple)
            and len(end) >= 3
        ):
            return (
                (float(start[0]), float(start[1]), float(start[2])),
                (float(end[0]), float(end[1]), float(end[2])),
            )
        return None

    def segment_point_objects(self, entity: Any) -> tuple[Any | None, Any | None]:
        """Return the COM point objects at the start and end of a segment.

        Unlike :meth:`read_segment_endpoints`, this returns the raw COM
        objects (``ISketchPoint``) rather than coordinate tuples, so they can
        be used in selection calls for angular dimensioning.

        Args:
            entity: SolidWorks sketch segment COM object.

        Returns:
            tuple[Any | None, Any | None]: ``(start_point_obj, end_point_obj)``;
            either element may be ``None`` if the attribute is absent.
        """
        start = self._adapter._attempt(lambda: entity.GetStartPoint2, default=None)
        end = self._adapter._attempt(lambda: entity.GetEndPoint2, default=None)
        return (start, end)

    def shared_segment_vertex(
        self, entity1: Any, entity2: Any
    ) -> tuple[Any, Any, Any] | None:
        """Find a vertex point shared by two sketch segments.

        Compares all four endpoint-object pairs (2 from each segment) using a
        coordinate tolerance of 1e-6 m.  Used by the angular-dimension
        pipeline to locate the pivot vertex between two lines.

        Args:
            entity1: First SolidWorks sketch segment COM object.
            entity2: Second SolidWorks sketch segment COM object.

        Returns:
            tuple[Any, Any, Any] | None: ``(shared_point_obj, point1_obj,
            point2_obj)`` where ``shared_point_obj`` is the common vertex
            (same object as ``point1_obj`` in current implementation), or
            ``None`` when no shared vertex is found.
        """
        points1 = self.segment_point_objects(entity1)
        points2 = self.segment_point_objects(entity2)
        tol = 1e-6
        for point1 in points1:
            xyz1 = self.point_xyz(point1)
            if xyz1 is None:
                continue
            for point2 in points2:
                xyz2 = self.point_xyz(point2)
                if xyz2 is None:
                    continue
                if (
                    abs(xyz1[0] - xyz2[0]) <= tol
                    and abs(xyz1[1] - xyz2[1]) <= tol
                    and abs(xyz1[2] - xyz2[2]) <= tol
                ):
                    return (point1, point1, point2)
        return None

    def smart_dimension_direction(self, dx: float, dy: float) -> int:
        """Map a 2-D direction vector to a SolidWorks dimension-direction constant.

        The dominant axis determines horizontal vs vertical; within each axis
        the sign selects left/right or up/down.

        Args:
            dx: Horizontal component of the dimension normal vector.
            dy: Vertical component of the dimension normal vector.

        Returns:
            int: One of the four ``swSmartDimensionDirection*`` constants
            from ``adapter.constants``:
            ``swSmartDimensionDirectionRight``,
            ``swSmartDimensionDirectionLeft``,
            ``swSmartDimensionDirectionUp``, or
            ``swSmartDimensionDirectionDown``.
        """
        if abs(dx) >= abs(dy):
            return (
                self._adapter.constants["swSmartDimensionDirectionRight"]
                if dx >= 0.0
                else self._adapter.constants["swSmartDimensionDirectionLeft"]
            )
        return (
            self._adapter.constants["swSmartDimensionDirectionUp"]
            if dy >= 0.0
            else self._adapter.constants["swSmartDimensionDirectionDown"]
        )

    def single_line_dimension_placement(
        self, entity: Any
    ) -> tuple[float, float, float, int] | None:
        """Compute the text-placement point and direction for a linear dimension.

        Reads the segment midpoint, computes the outward normal (perpendicular
        to the segment direction), offsets the placement point by 35 % of the
        segment length (clamped to 10–20 mm), and converts the normal to a
        SolidWorks dimension-direction constant.

        Args:
            entity: SolidWorks ``ISketchLine`` or ``ISketchArc`` COM object.

        Returns:
            tuple[float, float, float, int] | None:
            ``(text_x, text_y, text_z, direction)`` in metres, or ``None``
            when endpoint data is unavailable.

        Example::

            placement = service.single_line_dimension_placement(line_obj)
            if placement:
                text_x, text_y, text_z, direction = placement
        """
        endpoints = self.read_segment_endpoints(entity)
        if endpoints is None:
            return None

        (x1, y1, z1), (x2, y2, z2) = endpoints
        dx = x2 - x1
        dy = y2 - y1
        length = (dx * dx + dy * dy) ** 0.5
        if length <= 1e-9:
            return None

        mid_x = (x1 + x2) / 2.0
        mid_y = (y1 + y2) / 2.0
        mid_z = (z1 + z2) / 2.0

        normal_x = -dy / length
        normal_y = dx / length
        offset = max(0.01, min(0.02, length * 0.35))
        text_x = mid_x + normal_x * offset
        text_y = mid_y + normal_y * offset
        direction = self.smart_dimension_direction(normal_x, normal_y)
        return (text_x, text_y, mid_z, direction)

    def angular_dimension_placement(
        self, entity1: Any, entity2: Any
    ) -> tuple[float, float, float, int] | None:
        """Compute the text-placement point for an angular dimension between two lines.

        Detects the shared vertex, derives the two ray directions, bisects
        the angle, offsets the placement point by 15–30 mm along the bisector
        (clamped to 60 % of the shorter leg), and converts the bisector to a
        dimension-direction constant.

        Args:
            entity1: First SolidWorks sketch-line COM object.
            entity2: Second SolidWorks sketch-line COM object (must share a
                vertex with ``entity1``).

        Returns:
            tuple[float, float, float, int] | None:
            ``(text_x, text_y, text_z, direction)`` in metres, or ``None``
            when no shared vertex is found or segment data is unavailable.
        """
        endpoints1 = self.read_segment_endpoints(entity1)
        endpoints2 = self.read_segment_endpoints(entity2)
        if endpoints1 is None or endpoints2 is None:
            return None

        pts1 = endpoints1
        pts2 = endpoints2
        tol = 1e-6
        vertex = None
        ray1 = None
        ray2 = None
        for p1 in pts1:
            for p2 in pts2:
                if (
                    abs(p1[0] - p2[0]) <= tol
                    and abs(p1[1] - p2[1]) <= tol
                    and abs(p1[2] - p2[2]) <= tol
                ):
                    vertex = p1
                    ray1 = pts1[1] if pts1[0] == p1 else pts1[0]
                    ray2 = pts2[1] if pts2[0] == p2 else pts2[0]
                    break
            if vertex is not None:
                break

        if vertex is None or ray1 is None or ray2 is None:
            return None

        v1x = ray1[0] - vertex[0]
        v1y = ray1[1] - vertex[1]
        v2x = ray2[0] - vertex[0]
        v2y = ray2[1] - vertex[1]
        l1 = (v1x * v1x + v1y * v1y) ** 0.5
        l2 = (v2x * v2x + v2y * v2y) ** 0.5
        if l1 <= 1e-9 or l2 <= 1e-9:
            return None

        b1x = v1x / l1
        b1y = v1y / l1
        b2x = v2x / l2
        b2y = v2y / l2
        bis_x = b1x + b2x
        bis_y = b1y + b2y
        if abs(bis_x) <= 1e-9 and abs(bis_y) <= 1e-9:
            bis_x = -b1y
            bis_y = b1x

        bis_len = (bis_x * bis_x + bis_y * bis_y) ** 0.5
        bis_x /= bis_len
        bis_y /= bis_len
        offset = max(0.015, min(0.03, min(l1, l2) * 0.6))
        text_x = vertex[0] + bis_x * offset
        text_y = vertex[1] + bis_y * offset
        direction = self.smart_dimension_direction(bis_x, bis_y)
        return (text_x, text_y, vertex[2], direction)


class _DocumentRoutingService:
    """Resolve document identity and select the export-target document.

    Provides two helpers that isolate the policy for identifying which COM
    document object to use during export operations.  The service prefers the
    SolidWorks ``ActiveDoc`` when it matches the adapter\'s current model, and
    falls back gracefully when path or title data is unavailable.

    Attributes:
        _adapter: Back-reference to the owning ``PyWin32Adapter`` instance.
    """

    def __init__(self, adapter: "PyWin32Adapter") -> None:
        """Store a back-reference to the owning adapter.

        Args:
            adapter: The ``PyWin32Adapter`` instance that created this
                service.
        """
        self._adapter = adapter

    def document_identity(self, document: Any) -> tuple[str | None, str | None]:
        """Return the normalised absolute path and display title for a COM document.

        Tries ``document.GetPathName()`` first; falls back to
        ``getattr(document, 'GetPathName', None)`` for COM objects that expose
        the path as a property rather than a method.  Applies the same
        two-step pattern for ``GetTitle``.

        Args:
            document: A SolidWorks ``IModelDoc2`` COM object, or ``None``.

        Returns:
            tuple[str | None, str | None]: ``(absolute_path, title)`` where
            ``absolute_path`` is ``os.path.abspath`` normalised and
            ``title`` is the raw display title.  Either element is ``None``
            when the corresponding attribute is absent or empty.
        """
        if document is None:
            return None, None

        raw_path = self._adapter._attempt(lambda: document.GetPathName(), default=None)
        if raw_path is None:
            raw_path = self._adapter._attempt(
                lambda: getattr(document, "GetPathName", None), default=None
            )
        path_value = str(raw_path).strip() if raw_path else ""
        normalized_path = os.path.abspath(path_value) if path_value else None

        raw_title = self._adapter._attempt(lambda: document.GetTitle(), default=None)
        if raw_title is None:
            raw_title = self._adapter._attempt(
                lambda: getattr(document, "GetTitle", None), default=None
            )
        title_value = str(raw_title).strip() if raw_title else ""

        return normalized_path, title_value or None

    def resolve_export_target_doc(self) -> Any:
        """Resolve the safest document to use for export operations.

        Policy (in order):

        1. If ``adapter.currentModel`` is ``None``, use ``swApp.ActiveDoc``.
        2. If ``swApp.ActiveDoc`` is ``None``, use ``adapter.currentModel``.
        3. If both have path strings and the paths match, prefer
           ``swApp.ActiveDoc`` (it may have a more up-to-date state).
        4. If both have title strings that match, prefer ``swApp.ActiveDoc``.
        5. Otherwise fall back to ``adapter.currentModel``.

        Returns:
            Any: The SolidWorks ``IModelDoc2`` COM object to use for export,
            or ``None`` when neither ``swApp`` nor ``currentModel`` is set.
        """
        active_doc = (
            getattr(self._adapter.swApp, "ActiveDoc", None)
            if self._adapter.swApp
            else None
        )
        if self._adapter.currentModel is None:
            return active_doc
        if active_doc is None:
            return self._adapter.currentModel

        current_path, current_title = self.document_identity(self._adapter.currentModel)
        active_path, active_title = self.document_identity(active_doc)

        if current_path and active_path:
            return (
                active_doc
                if current_path == active_path
                else self._adapter.currentModel
            )
        if current_title and active_title and current_title == active_title:
            return active_doc
        return self._adapter.currentModel


#: Members the ``list_features`` tree walk actually reads on each feature
#: dispatch. Flagging just these instead of the whole ``IFeature`` interface
#: (~100 names, ~27 ms per object) is what keeps the walk cheap: the flag
#: cache in ``sw_type_info`` is keyed by ``id(obj)``, and every feature here
#: is a freshly returned dispatch, so a full-interface flag never hits that
#: cache and pays its full cost on every single feature.
_WALK_MEMBERS = ("GetNextFeature", "GetTypeName2", "IsSuppressed", "IsSuppressed2")


class _FeatureSelectionService:
    """Encapsulate feature-selection strategies and name-candidate expansion.

    SolidWorks allows features to be selected by bare name or by the
    ``<name>@<document>`` qualified syntax.  Several selection APIs also
    exist with different levels of support across SolidWorks versions.
    This service centralises all of that complexity so the main adapter
    methods stay thin.

    Attributes:
        _adapter: Back-reference to the owning ``PyWin32Adapter`` instance.
    """

    def __init__(self, adapter: "PyWin32Adapter") -> None:
        """Store a back-reference to the owning adapter.

        Args:
            adapter: The ``PyWin32Adapter`` instance that created this
                service.
        """
        self._adapter = adapter

    @staticmethod
    def normalize_feature_name(raw_name: str | None) -> str:
        """Normalise a feature name for case-insensitive comparison.

        Strips surrounding whitespace and quotes then converts to
        ``casefold``-lowercase so that mixed-case names such as
        ``'Boss-Extrude1'``, ``" boss-extrude1 "`` and ``'"Boss-Extrude1"'``
        all compare equal.

        Args:
            raw_name: Raw feature name string, or ``None``.

        Returns:
            str: Normalised name.  Empty string when ``raw_name`` is
            ``None`` or blank.

        Example::

            svc.normalize_feature_name('"Boss-Extrude1"') == 'boss-extrude1'
        """
        return str(raw_name or "").strip().strip('"').casefold()

    def build_feature_candidate_names(
        self, feature_name: str, target_doc: Any
    ) -> list[str]:
        """Build a list of bare and document-qualified selection candidates.

        SolidWorks requires the ``"<name>@<document>"`` syntax for
        ``SelectByID2`` on assembly contexts.  This method tries to read the
        document title and produces both bare and qualified variants so that
        callers do not need to duplicate that logic.

        Args:
            feature_name: The bare feature name as supplied by the caller
                (e.g. ``"Boss-Extrude1"``).
            target_doc: SolidWorks ``IModelDoc2`` COM object whose title is
                used to form the qualified name.  Errors reading the title
                are silently swallowed.

        Returns:
            list[str]: Candidate list, always including ``feature_name`` as
            the first element.  Qualified variants are appended when a non-
            empty title is available.  Example::

                ["Boss-Extrude1", "Boss-Extrude1@Part1", "Boss-Extrude1@Part1.SLDPRT"]
        """
        doc_title = ""
        doc_stem = ""
        try:
            raw_title = str(target_doc.GetTitle() or "").strip()
            if raw_title:
                doc_title = raw_title
                doc_stem = raw_title.rsplit(".", 1)[0]
        except Exception:
            pass

        candidates: list[str] = [feature_name]
        if doc_stem:
            candidates.append(f"{feature_name}@{doc_stem}")
        if doc_title and doc_title != doc_stem:
            candidates.append(f"{feature_name}@{doc_title}")
        return candidates

    def try_select_by_feature_name(
        self,
        target_doc: Any,
        feature_name: str,
        append: bool = False,
    ) -> dict[str, Any] | None:
        """Select via ``FeatureByName`` + ``IFeature::Select2`` (first strategy).

        Delegates to the shared ``features._select_feature_by_name`` helper -
        the path suppress/rename already rely on, and the one confirmed live
        on R2026x for solid features, sketches and reference planes. It does
        not resolve assembly components, which fall through to
        :meth:`try_select_by_component`.

        Args:
            target_doc: SolidWorks ``IModelDoc2`` COM object (the adapter's
                ``currentModel``; the helper reads it from the adapter).
            feature_name: Feature name; any ``@document`` qualifier is
                stripped by the helper.
            append: Add to the current selection. Defaults to False.

        Returns:
            dict[str, Any] | None: Success payload (same schema as
            :meth:`try_select_by_extension`) with ``entity_type`` set to
            ``"feature-name"``, or ``None`` when it could not be selected.
        """
        if "@" in feature_name:
            # FeatureByName only sees this document's own tree. A name
            # qualified with anything but this document (e.g. a component
            # path "Front Plane@Part1-1@Assem1") must reach the qualified
            # SelectByID2 strategies, or the assembly's own "Front Plane"
            # would be selected instead.
            bare = feature_name.split("@", 1)[0]
            own_names = self.build_feature_candidate_names(bare, target_doc)
            if feature_name not in own_names:
                return None
        feature = _select_feature_by_name(self._adapter, feature_name, append)
        if feature is None:
            return None
        selected_name = self._adapter._attempt(
            lambda: str(feature.Name or ""), default=""
        )
        return {
            "selected": True,
            "feature_name": feature_name,
            "selected_name": selected_name or feature_name.split("@", 1)[0],
            "entity_type": "feature-name",
        }

    def try_select_by_extension(
        self,
        target_doc: Any,
        candidate_names: list[str],
        feature_name: str,
        append: bool = False,
    ) -> dict[str, Any] | None:
        """Attempt feature selection via ``Extension.SelectByID2``.

        Iterates the Cartesian product of ``candidate_names`` × entity-type
        strings.  Entity types tried (in order): ``"BODYFEATURE"``,
        ``"COMPONENT"``, ``"SKETCH"``, ``"PLANE"``, ``"MATE"``, ``""`` (auto).
        Returns on the first successful selection.

        Args:
            target_doc: SolidWorks ``IModelDoc2`` COM object.
            candidate_names: Ordered list of name strings to try (bare and
                qualified variants from :meth:`build_feature_candidate_names`).
            feature_name: The original caller-supplied name, included in the
                result payload for traceability.
            append: Add to the current selection. Defaults to False.

        Returns:
            dict[str, Any] | None: On success, a result dict with keys
            ``selected``, ``feature_name``, ``selected_name``,
            ``entity_type``.  ``None`` when all attempts fail.
        """
        entity_types = ["BODYFEATURE", "COMPONENT", "SKETCH", "PLANE", "MATE", ""]
        for candidate in candidate_names:
            for entity_type in entity_types:
                try:
                    # Callout must be a VT_DISPATCH null; Python None is a
                    # Type mismatch (runbook #11, confirmed live 2026-10-13).
                    selected = target_doc.Extension.SelectByID2(
                        candidate,
                        entity_type,
                        0,
                        0,
                        0,
                        append,
                        0,
                        _null_callout(),
                        0,
                    )
                    if selected:
                        return {
                            "selected": True,
                            "feature_name": feature_name,
                            "selected_name": candidate,
                            "entity_type": entity_type or "auto",
                        }
                except Exception:
                    continue
        return None

    def try_select_by_component(
        self,
        target_doc: Any,
        candidate_names: list[str],
        feature_name: str,
        append: bool = False,
    ) -> dict[str, Any] | None:
        """Attempt component selection for assembly-context features.

        Calls ``target_doc.GetComponentByName`` (when available) and then
        tries three selector methods on the resulting component object:
        ``Select4(False, None, False)``, ``Select(False,)``, and
        ``Select2(False, 0)``.

        This path handles assembly components that are not reachable through
        ``SelectByID2`` alone.

        Args:
            target_doc: SolidWorks ``IAssemblyDoc`` or ``IModelDoc2`` COM
                object.
            candidate_names: List of candidate name strings.  Only the part
                before the first ``@`` is used as the component name.
            feature_name: Original caller-supplied name for the result
                payload.
            append: Add to the current selection. Defaults to False.

        Returns:
            dict[str, Any] | None: Success dict (same schema as
            :meth:`try_select_by_extension`) or ``None`` when not applicable
            or all attempts fail.
        """
        get_component_by_name = getattr(target_doc, "GetComponentByName", None)
        if not callable(get_component_by_name):
            return None

        for candidate in candidate_names:
            component_name = candidate.split("@", 1)[0]
            component = self._adapter._attempt(
                lambda name=component_name: get_component_by_name(name),  # type: ignore[misc]
                default=None,
            )
            if component is None:
                continue
            for method_name, args in [
                ("Select4", (append, None, False)),
                ("Select", (append,)),
                ("Select2", (append, 0)),
            ]:
                selector = getattr(component, method_name, None)
                if not callable(selector):
                    continue
                try:
                    if bool(selector(*args)):
                        return {
                            "selected": True,
                            "feature_name": feature_name,
                            "selected_name": component_name,
                            "entity_type": f"component:{method_name}",
                        }
                except Exception:
                    continue
        return None

    def try_select_by_feature_tree(
        self,
        target_doc: Any,
        feature_name: str,
        candidate_names: list[str],
        append: bool = False,
    ) -> dict[str, Any] | None:
        """Walk the SolidWorks feature tree and select the first matching feature.

        Iterates via ``FirstFeature`` / ``GetNextFeature`` (up to 10 000
        features as a runaway guard) and compares each feature\'s ``Name``
        attribute against the normalised candidate set.  Matching is
        case-insensitive and also strips the ``@document`` qualifier.

        This is the most expensive selection strategy and is only attempted
        after :meth:`try_select_by_extension` and
        :meth:`try_select_by_component` have both failed.

        Args:
            target_doc: SolidWorks ``IModelDoc2`` COM object.
            feature_name: Original caller-supplied name for the result
                payload.
            candidate_names: Candidate names used to build the normalised
                match set.
            append: Add to the current selection. Defaults to False.

        Returns:
            dict[str, Any] | None: Success dict (same schema as
            :meth:`try_select_by_extension`) with ``entity_type`` set to
            ``"feature-tree"``, or ``None`` when no match is found.
        """
        normalized_candidates = {
            self.normalize_feature_name(c)
            for c in candidate_names
            if self.normalize_feature_name(c)
        }
        normalized_bases = {c.split("@", 1)[0] for c in normalized_candidates if c}

        feature = self._adapter._attempt(lambda: target_doc.FirstFeature())
        guard = 0
        while feature and guard < 10000:
            guard += 1
            feature_ref = feature
            # Unflagged, GetNextFeature/Select2 resolve as properties and the
            # walk dies with "Member not found" (confirmed live 2026-10-13).
            self._adapter._attempt(
                lambda f=feature_ref: sw_type_info.flag_members(  # type: ignore[misc]
                    f, "GetNextFeature", "Select2"
                ),
                default=0,
            )
            tree_name = self._adapter._attempt(
                lambda current_feature=feature_ref: str(current_feature.Name or ""),  # type: ignore[misc]
                default="",
            )
            if self._matches_candidate_name(
                tree_name, normalized_candidates, normalized_bases
            ):
                try:
                    if feature.Select2(append, 0):
                        return {
                            "selected": True,
                            "feature_name": feature_name,
                            "selected_name": tree_name or feature_name,
                            "entity_type": "feature-tree",
                        }
                except Exception:
                    pass
            next_feature = self._adapter._attempt(
                lambda current_feature=feature_ref: current_feature.GetNextFeature()  # type: ignore[misc]
            )
            if next_feature is None:
                break
            feature = next_feature
        return None

    @classmethod
    def _matches_candidate_name(
        cls,
        raw_name: str | None,
        normalized_candidates: set[str],
        normalized_bases: set[str],
    ) -> bool:
        """Check whether a raw feature name matches candidate name sets.

        Args:
            raw_name: Name read from the feature tree.
            normalized_candidates: Full normalized candidate names.
            normalized_bases: Candidate names with any ``@doc`` suffix removed.

        Returns:
            bool: ``True`` when name matches either full or base candidate sets.
        """
        normalized_name = cls.normalize_feature_name(raw_name)
        if not normalized_name:
            return False
        if normalized_name in normalized_candidates:
            return True
        return normalized_name.split("@", 1)[0] in normalized_bases

    def select_feature(self, feature_name: str, append: bool = False) -> dict[str, Any]:
        """Run the feature-selection strategies in order; first success wins.

        Order: ``FeatureByName`` (cheapest, proven live), ``SelectByID2``
        over candidate names x entity types (planes, mates), component
        selection (assemblies), then a feature-tree walk.

        Args:
            feature_name: Feature name requested by caller.
            append: Add to the current selection. Defaults to False.

        Returns:
            dict[str, Any]: Selection payload; ``selected`` is False only when
            every strategy failed (the adapter maps that to an ERROR).
        """
        target_doc = self._adapter.currentModel

        result = self.try_select_by_feature_name(target_doc, feature_name, append)
        if result:
            return result

        candidate_names = self.build_feature_candidate_names(feature_name, target_doc)

        result = self.try_select_by_extension(
            target_doc, candidate_names, feature_name, append
        )
        if result:
            return result

        result = self.try_select_by_component(
            target_doc, candidate_names, feature_name, append
        )
        if result:
            return result

        result = self.try_select_by_feature_tree(
            target_doc, feature_name, candidate_names, append
        )
        if result:
            return result

        return {
            "selected": False,
            "feature_name": feature_name,
            "selected_name": feature_name,
        }

    def list_features(
        self, include_suppressed: bool = False, max_assembly_depth: int = 2
    ) -> list[dict[str, Any]]:
        """Enumerate model features, including assembly component trees.

        For a Part document, returns that document's own feature list only
        (unchanged from prior behavior). For an Assembly document, also
        flattens in every resolved top-level component's features — and,
        recursively, sub-assembly components' features up to
        ``max_assembly_depth`` — tagged with ``component``/``component_path``
        so callers can tell which document each descriptor came from.

        Args:
            include_suppressed: Include suppressed features when ``True``.
            max_assembly_depth: How many levels of components to list: 0 is
                the assembly's own tree alone (a GlauCO session's depth 0
                still gave its parts' features, 259 rows), 1 adds its
                components' features. Ignored for Part documents.

        Returns:
            list[dict[str, Any]]: Ordered, flattened feature descriptors.
        """
        document = self._adapter.currentModel
        features = self._list_document_features(document, include_suppressed)
        if max_assembly_depth < 1:
            return features

        # GetType resolves as a property (not a method) on some COM dispatch
        # instances - notably a freshly-fetched swApp.ActiveDoc, as opposed
        # to a document just returned by OpenDoc6/NewDocument. Calling it
        # with parens unconditionally raises "'int' object is not callable"
        # on those, silently swallowed by _attempt, which would otherwise
        # make every Assembly document look like doc_type 0. Route through
        # _get_attr_or_call so both forms work regardless of flagging state.
        doc_type = self._adapter._attempt(
            lambda: int(self._adapter._get_attr_or_call(document, "GetType") or 0),
            default=0,
        )
        if doc_type == self._adapter.constants.get("swDocASSEMBLY", 2):
            sw_type_info.flag_doc(document, doc_type)
            features.extend(
                self._list_assembly_component_features(
                    document, include_suppressed, max_assembly_depth - 1, None
                )
            )

        return features

    def _list_document_features(
        self,
        document: Any,
        include_suppressed: bool,
        component: str | None = None,
        component_path: str | None = None,
        component_parent: str | None = None,
    ) -> list[dict[str, Any]]:
        """Enumerate one document's own features using primary and fallback
        traversal paths.

        Args:
            document: SolidWorks ``IModelDoc2`` COM object to traverse.
            include_suppressed: Include suppressed features when ``True``.
            component: Owning component name to tag every descriptor with,
                or ``None`` for the document's own (non-component) features.
            component_path: Owning component's resolved document path, or
                ``None`` to match ``component``.
            component_parent: Immediate parent component's name (the
                sub-assembly instance ``component`` is nested inside), or
                ``None`` when ``component`` is a top-level component (or
                itself ``None``). Lets callers reconstruct the component
                tree from the flat result — see ``build_component_tree``.

        Returns:
            list[dict[str, Any]]: Ordered feature descriptors.
        """
        features: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()

        feature = self._adapter._attempt(lambda: document.FirstFeature())
        # Flag only the members this walk reads (see ``_WALK_MEMBERS``) so
        # methods like GetNextFeature work, without paying the cost of
        # flagging the entire IFeature interface on every fresh dispatch.
        if feature is not None:
            self._adapter._attempt(
                lambda f=feature: sw_type_info.flag_members(f, *_WALK_MEMBERS),  # type: ignore[misc]
                default=0,
            )
        pos = 0
        guard = 0
        while feature and guard < 10000:
            self._append_feature_to(
                features,
                seen,
                feature,
                pos,
                include_suppressed,
                component=component,
                component_path=component_path,
                component_parent=component_parent,
            )
            pos += 1
            guard += 1
            next_feature = self._adapter._attempt(
                lambda current_feature=feature: current_feature.GetNextFeature()  # type: ignore[misc]
            )
            if next_feature is None:
                break
            feature = next_feature
            # Flag each new feature dispatch
            if feature is not None:
                self._adapter._attempt(
                    lambda f=feature: sw_type_info.flag_members(f, *_WALK_MEMBERS),  # type: ignore[misc]
                    default=0,
                )

        # Augment the forward traversal with FeatureByPositionReverse when it
        # came up short. Some SolidWorks COM/type-library combinations stop
        # GetNextFeature at the system folders even though later sketches and
        # body features exist. The dedupe set keeps this fallback safe when
        # both traversals return the same entries. When the forward walk
        # already visited every top-level feature, the second walk (about
        # three more round trips per feature) found nothing new.
        feature_manager = getattr(document, "FeatureManager", None)
        count = self._adapter._attempt(
            lambda: int(feature_manager.GetFeatureCount(True) or 0),  # type: ignore[union-attr]
            default=0,
        )
        if count and pos >= count:
            return features
        # FeatureByPositionReverse is zero-based. Starting at one silently
        # skipped the newest feature (typically the just-created extrusion).
        for reverse_pos in range(0, count or 0):
            feature = self._adapter._attempt(
                lambda pos=reverse_pos: document.FeatureByPositionReverse(pos)
            )
            if feature is None:
                continue
            self._append_feature_to(
                features,
                seen,
                feature,
                (count or 0) - reverse_pos - 1,
                include_suppressed,
                component=component,
                component_path=component_path,
                component_parent=component_parent,
            )

        return features

    def _list_assembly_component_features(
        self,
        assembly_doc: Any,
        include_suppressed: bool,
        depth_remaining: int,
        parent_component: str | None,
    ) -> list[dict[str, Any]]:
        """Traverse an assembly's top-level components and flatten their
        features into the same shape ``_list_document_features`` produces.

        A component that resolves to another Assembly is expanded (its own
        features plus a recursive pass over its components) only while
        ``depth_remaining > 0``; beyond that it is represented by a single
        bare descriptor (name + path) instead of being expanded further.
        Part components are always expanded fully — they have no further
        nesting, so there is no unbounded-recursion risk from doing so.

        Args:
            assembly_doc: SolidWorks ``IAssemblyDoc``/``IModelDoc2`` COM
                object whose top-level components to traverse.
            include_suppressed: Include suppressed features when ``True``.
            depth_remaining: Sub-assembly recursion budget remaining.
            parent_component: Name of the component ``assembly_doc`` itself
                is nested inside, or ``None`` when ``assembly_doc`` is the
                top-level document. Tags every descriptor produced here
                with this as ``component_parent``.

        Returns:
            list[dict[str, Any]]: Flattened, component-tagged descriptors.
        """
        results: list[dict[str, Any]] = []
        assembly_swdoc_type = self._adapter.constants.get("swDocASSEMBLY", 2)

        components = self._adapter._attempt(
            lambda: assembly_doc.GetComponents(True), default=None
        )
        if not components:
            return results

        for component in components:
            component_name = str(
                self._adapter._attempt(
                    lambda c=component: self._adapter._get_attr_or_call(c, "Name2"),
                    default="",
                )
                or ""
            )

            # IComponent2.GetModelDoc2 raises "Member not found" on an
            # unflagged component dispatch under late binding - dynamic
            # dispatch returns a speculative callable for unknown attribute
            # names that only fails once actually invoked. Flag before
            # resolving, per the CLAUDE.md convention of flagging every
            # intermediate dispatch this code acquires.
            self._adapter._attempt(
                lambda c=component: sw_type_info.flag_methods(c, "IComponent2"),
                default=0,
            )
            resolved_doc = self._adapter._attempt(
                lambda c=component: self._adapter._get_attr_or_call(c, "GetModelDoc2"),
                default=None,
            )
            if resolved_doc is None:
                results.append(
                    {
                        "name": component_name,
                        "type": "UnresolvedComponent",
                        "suppressed": False,
                        "position": -1,
                        "component": component_name,
                        "component_path": None,
                        "component_parent": parent_component,
                    }
                )
                continue

            # Same property-vs-method ambiguity as the top-level GetType
            # check above - route through _get_attr_or_call rather than
            # calling GetType() directly.
            resolved_doc_type = self._adapter._attempt(
                lambda d=resolved_doc: int(
                    self._adapter._get_attr_or_call(d, "GetType") or 0
                ),
                default=0,
            )
            sw_type_info.flag_doc(resolved_doc, resolved_doc_type)
            component_path, _title = self._adapter._document_routing.document_identity(
                resolved_doc
            )

            if resolved_doc_type == assembly_swdoc_type and depth_remaining <= 0:
                # Depth limit reached: identify the sub-assembly component
                # without expanding its own features or its components.
                results.append(
                    {
                        "name": component_name,
                        "type": "Component",
                        "suppressed": False,
                        "position": -1,
                        "component": component_name,
                        "component_path": component_path,
                        "component_parent": parent_component,
                    }
                )
                continue

            results.extend(
                self._list_document_features(
                    resolved_doc,
                    include_suppressed,
                    component=component_name,
                    component_path=component_path,
                    component_parent=parent_component,
                )
            )

            if resolved_doc_type == assembly_swdoc_type:
                results.extend(
                    self._list_assembly_component_features(
                        resolved_doc,
                        include_suppressed,
                        depth_remaining - 1,
                        component_name,
                    )
                )

        return results

    def _append_feature_to(
        self,
        features: list[dict[str, Any]],
        seen: set[tuple[str, str]],
        feature: Any,
        position: int,
        include_suppressed: bool,
        component: str | None = None,
        component_path: str | None = None,
        component_parent: str | None = None,
    ) -> None:
        """Append one feature descriptor when dedupe and suppression rules allow.

        Args:
            features: Output list being populated.
            seen: Dedupe set of ``(name, type)`` keys.
            feature: Feature COM object.
            position: Display position index.
            include_suppressed: Include suppressed entries when ``True``.
            component: Owning component name, or ``None`` for a document's
                own (non-component) feature.
            component_path: Owning component's resolved document path, or
                ``None`` to match ``component``.
            component_parent: Immediate parent component's name, or
                ``None`` for a top-level component or a document's own
                feature.
        """
        name = str(getattr(feature, "Name", ""))
        feature_type = str(
            self._adapter._attempt(
                lambda: self._adapter._get_attr_or_call(feature, "GetTypeName2"),
                default="Unknown",
            )
        )
        if feature_type == feature_editing.INSTANT3D:
            # An Instant3D boss or cut; GetTypeName says which (pitfall #43).
            feature_type = feature_editing.instant3d_type(
                self._adapter._attempt(
                    lambda: self._adapter._get_attr_or_call(feature, "GetTypeName")
                )
            )
        dedupe_key = (name, feature_type)
        if dedupe_key in seen:
            return
        seen.add(dedupe_key)

        suppressed = self._is_feature_suppressed(feature)
        if not include_suppressed and suppressed:
            return

        features.append(
            {
                "name": name,
                "type": feature_type,
                "suppressed": suppressed,
                "position": position,
                "component": component,
                "component_path": component_path,
                "component_parent": component_parent,
            }
        )

    def _is_feature_suppressed(self, feature: Any) -> bool:
        """Determine feature suppression state across COM API variants.

        Args:
            feature: Feature COM object.

        Returns:
            bool: ``True`` when feature is suppressed.
        """
        suppressed_direct = self._adapter._attempt(
            lambda: feature.IsSuppressed(), default=None
        )
        if suppressed_direct is not None:
            return bool(suppressed_direct)

        suppressed_result = self._adapter._attempt(
            lambda: feature.IsSuppressed2(0, []), default=None
        )
        if isinstance(suppressed_result, (tuple, list)):
            return bool(suppressed_result[0]) if suppressed_result else False
        return bool(suppressed_result) if suppressed_result is not None else False


class PyWin32Adapter(
    SolidWorksAnalysisMixin,
    SolidWorksBodiesMixin,
    SolidWorksConfigurationsMixin,
    SolidWorksDrawingStandardMixin,
    SolidWorksDocumentationMixin,
    SolidWorksEquationsMixin,
    SolidWorksHolesMixin,
    SolidWorksThreadsMixin,
    SolidWorksHelixMixin,
    SolidWorksSketchMixin,
    SolidWorksFeaturesMixin,
    SolidWorksSaveBodiesMixin,
    SolidWorksImportMixin,
    SolidWorksLoadedDocumentsMixin,
    SolidWorksReferenceGeometryMixin,
    SolidWorksAppearanceMixin,
    SolidWorksComponentReplaceMixin,
    SolidWorksIOMixin,
    SolidWorksSelectionMixin,
    SolidWorksAdapter,
):
    """SolidWorks adapter using pywin32 COM integration.

    This adapter provides direct COM integration with SolidWorks using pywin32, enabling
    real-time automation and control of SolidWorks applications on Windows.

    Args:
        config (dict[str, Any] | None): Configuration values for the operation. Defaults to
                                        None.

    Raises:
        SolidWorksMCPError: PyWin32Adapter requires Windows platform.

    Attributes:
        constants (Any): The constants value.

    Example:
                        ```python
                        adapter = PyWin32Adapter({'timeout': 30})
                        result = await adapter.connect()
                        if result.status == AdapterResultStatus.SUCCESS:
                            print("Connected to SolidWorks successfully")
                        ```
    """

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        """Initialize PyWin32Adapter with configuration.

        Args:
            config (dict[str, Any] | None): Configuration values for the operation. Defaults to
                                            None.

        Returns:
            None: None.

        Raises:
            SolidWorksMCPError: PyWin32Adapter requires Windows platform.

        Example:
                            ```python
                            config = {
                                "timeout": 30,
                                "auto_connect": True,
                                "startup_timeout": 60
                            }
                            adapter = PyWin32Adapter(config)
                            ```
        """
        if not PYWIN32_AVAILABLE:
            raise SolidWorksMCPError(
                "pywin32 is not available. Install with: pip install pywin32"
            )

        if platform.system() != "Windows":
            raise SolidWorksMCPError("PyWin32Adapter requires Windows platform")

        super().__init__(config)

        self.swApp: Any | None = None
        self.currentModel: Any | None = None
        self.currentSketch: Any | None = None
        self.currentSketchManager: Any | None = None
        self._last_sketch_name: str | None = None
        # The sketch edit_sketch opened, as it found it (feature_editing).
        self._opened_sketch: dict[str, Any] | None = None
        self._sketch_count: int = 0  # incremented each time a sketch is created
        self._sketch_entities: dict[str, Any] = {}
        # Cached (center_x_mm, center_y_mm) for entities whose center can't be
        # recovered via ``GetCenterPoint`` — currently polygons, which register
        # as a SAFEARRAY of segment handles (no single dispatch to read from).
        # ``sketch_circular_pattern`` reads this to derive the seed-to-axis
        # offset for polygon seeds.
        self._sketch_entity_centers: dict[str, tuple[float, float]] = {}
        self._sketch_entity_counter = 0
        self._com_initialized = False
        # Thread that initialised the COM apartment (see _handle_com_operation).
        self._com_thread_id: int | None = None
        # The connected SolidWorks' frame window, and how deep in nested
        # _handle_com_operation calls we are (only the outermost one keeps the
        # window minimized and watches for dialogs).
        self._window: SolidWorksWindow | None = None
        # Remembers that the user wants that window minimized, across
        # operations and adapters (see MinimizeKeeper).
        self._keeper: MinimizeKeeper | None = None
        # Held through each outermost operation so the user's Stage Manager
        # keeps SolidWorks in its strip (automation_signal).
        self._automation_signal = AutomationSignal()
        # The connected SolidWorks' process (read from its window), and
        # whether it has exited with no SolidWorks to reconnect to yet.
        self._sw_process_id = 0
        self._solidworks_lost = False
        # How connect picked the SolidWorks (SOLIDWORKS_MCP_SOLIDWORKS_PID),
        # the process it bound by id (0: shared), why the last connect bound
        # nothing because of that setting, and the ROT access (tests set it).
        self._instance_choice = InstanceChoice()
        self._chosen_pid = 0
        self._connect_problem: str | None = None
        self._processes: SolidWorksProcesses | None = None
        # The document SolidWorks had active when this session's last call
        # ended (``None``: none), once a call has ended.
        self._last_active_document: tuple[str, str] | None = None
        self._active_document_seen = False
        # This server's entry in the session register (other MCP servers on
        # the same SolidWorks), the document it last recorded there, and the
        # warning for the next reply when another server is on that document.
        self._sessions = SessionRegister(session_directory())
        # The files this server wrote, kept across restarts for the save
        # guard (saving.ledger_owns).
        self._file_ledger = FileLedger(ledger_path())
        self._recorded_document: tuple[str, str] | None = None
        self._document_notice: str | None = None
        self._operation_depth = 0
        # The window the user was in when an operation last started with
        # SolidWorks minimized; the focus goes back there.
        self._user_focus = 0

        # COM constants (equivalent to SolidWorks API constants)
        self.constants = {
            # Document types
            "swDocPART": 1,
            "swDocASSEMBLY": 2,
            "swDocDRAWING": 3,
            # Selection types
            "swSelFACES": 1,
            "swSelEDGES": 2,
            "swSelVERTICES": 3,
            "swSelSKETCHSEGS": 4,
            "swSelSKETCHPOINTS": 5,
            "swSelDATUMPLANES": 6,
            # Feature end conditions
            "swEndCondBlind": 0,
            "swEndCondThroughAll": 1,
            "swEndCondUpToNext": 2,
            "swEndCondUpToSurface": 3,
            "swEndCondOffset": 4,
            "swEndCondUpToVertex": 5,
            "swEndCondMidPlane": 6,
            "swEndCondThroughAllBoth": 9,
            # Dimension preferences / directions
            "swInputDimValOnCreate": 10,
            "swSketchAcceptNumericInput": 372,
            "swSketchCreateDimensionOnlyWhenEntered": 520,
            "swScaleSketchOnFirstDimension": 642,
            "swSmartDimensionDirectionRight": 0,
            "swSmartDimensionDirectionUp": 1,
            "swSmartDimensionDirectionLeft": 2,
            "swSmartDimensionDirectionDown": 3,
        }

        self._session_coordinator = _ComSessionCoordinator(self)
        self._sketch_geometry = _SketchGeometryService(self)
        self._document_routing = _DocumentRoutingService(self)
        self._feature_selector = _FeatureSelectionService(self)

    def _initialize_com_apartment(self) -> None:
        """Initialize COM apartment once per adapter lifetime until disconnect.

        This helper keeps COM initialization balanced and explicit so failure paths can
        deterministically release COM resources.
        """
        self._session_coordinator.initialize_com_apartment()

    def _uninitialize_com_apartment(self) -> None:
        """Uninitialize COM apartment when it was initialized by this adapter."""
        self._session_coordinator.uninitialize_com_apartment()

    async def _acquire_solidworks_application(self) -> Any:
        """Acquire a running SolidWorks COM server or start one with retries.

        Returns:
            Any: SolidWorks application COM object.

        Raises:
            SolidWorksMCPError: If no application instance can be obtained.
        """
        return await self._session_coordinator.acquire_solidworks_application()

    async def _wait_for_server_ready(self, app: Any) -> None:
        """Wait until the SolidWorks COM server reports readiness.

        Args:
            app: SolidWorks application COM object.

        Raises:
            SolidWorksMCPError: If readiness probe times out.
        """
        await self._session_coordinator.wait_for_server_ready(app)

    async def connect(self) -> None:
        """Connect to SolidWorks COM and prepare automation-safe session state.

        Raises:
            SolidWorksMCPError: If connection or readiness checks fail.
        """
        await self._session_coordinator.connect()

    async def disconnect(self) -> None:
        """Disconnect from SolidWorks application.

        Properly disconnects from SolidWorks COM interface and cleans up resources. This method
        should always be called when finished to prevent memory leaks.

        Note: - Clears references to current model and application - Uninitialize COM apartment
        - Does not close SolidWorks application itself

        Returns:
            None: None.

        Example:
                            ```python
                            try:
                                await adapter.connect()
                                # ... do work ...
                            finally:
                                await adapter.disconnect()
                            ```
        """
        await self._session_coordinator.disconnect()
        self._sessions.forget()
        self._recorded_document = None
        self._document_notice = None

    def is_connected(self) -> bool:
        """Check if connected to SolidWorks.

        Returns:
            bool: True if connected, otherwise False.

        Example:
                            ```python
                            if adapter.is_connected():
                                print("Ready to automate SolidWorks")
                            else:
                                await adapter.connect()
                            ```
        """
        return self.swApp is not None

    def is_application_running(self) -> bool:
        """Whether a SolidWorks instance is already running, without starting one.

        Attaches with ``GetActiveObject`` only. The server uses it to connect
        in the background after the MCP handshake without launching
        SolidWorks; a tool call still launches it through ``connect``. Must run
        on the thread that will call ``connect`` (the event-loop thread): it
        initialises that thread's COM apartment, which ``connect`` then reuses.
        With ``SOLIDWORKS_MCP_SOLIDWORKS_PID`` it reads the running object
        table's names and the process list instead, and binds nothing: whether
        that process might be reached, or for ``auto`` whether a SolidWorks no
        other server is bound to might be (connect finds out for sure).

        Returns:
            bool: True when ``SldWorks.Application`` (or the SolidWorks the
            setting picks) is in the running object table.
        """
        if not PYWIN32_AVAILABLE:
            return False
        self._session_coordinator.initialize_com_apartment()
        try:
            choice = instance_choice()
        except InstanceUnavailable:
            return False
        if not choice.shared:
            processes = self._solidworks_processes()
            if choice.mode == PINNED:
                census = self._attempt(lambda: processes.census(probe=False))
                return census is not None and choice.pid in census.reachable
            return bool(self._attempt(lambda: processes.free(probe=False), default=0))
        try:
            return win32com.client.GetActiveObject("SldWorks.Application") is not None
        except pywintypes.com_error:
            return False

    def _solidworks_processes(self) -> SolidWorksProcesses:
        """The running SolidWorks, through the ROT (tests set ``_processes``)."""
        if self._processes is not None:
            return self._processes
        return SolidWorksProcesses(pythoncom, self._sessions, identify=self._process_of)

    def _process_of(self, raw: Any) -> int:
        """The process id of the SolidWorks behind a bound ROT entry.

        ``ISldWorks.GetProcessID``: how the shared ``SldWorks.Application``
        entry, whose name says nothing, is told apart (COM pitfall #68).

        Args:
            raw: The entry's object, as ``IDispatch``.

        Returns:
            int: Its process id.
        """
        return int(self._get_attr_or_call(_dynamic_dispatch(raw), "GetProcessID"))

    def _record_binding(self) -> None:
        """Write the SolidWorks this server is now bound to in its session file.

        Another server with ``SOLIDWORKS_MCP_SOLIDWORKS_PID=auto`` leaves that
        SolidWorks alone. The document is written as calls end.
        """
        self._recorded_document = None
        self._sessions.record(self._sw_process_id, None)

    def connection_problem(self) -> str | None:
        """Why this server is not connected, when its SolidWorks choice is the reason.

        Set by a connect that bound nothing because of
        ``SOLIDWORKS_MCP_SOLIDWORKS_PID`` (that process isn't running, no
        SolidWorks is free). Also the SolidWorks that setting bound, once it
        has exited: the server binds no other, and a tool that looks for the
        active document first never calls SolidWorks to find out, so only
        Win32 is asked whether that process still runs. The tool boundary
        puts the reason in the replies that fail for want of a connection,
        which otherwise say only "Not connected" or "No active model".

        Returns:
            str | None: The reason, or None (connected, or another reason).
        """
        if self.swApp is None:
            return self._connect_problem
        pid = self._chosen_pid
        if not pid or self._instance_choice.shared:
            return None
        if self._attempt(lambda: self._solidworks_processes().alive(pid), default=True):
            return None
        return exited_message(
            "The SolidWorks this server was connected to has exited (it was "
            "closed or crashed)",
            self._instance_choice,
            pid,
        )

    async def health_check(self) -> AdapterHealth:
        """Get adapter health status.

        Performs comprehensive health check including connection status, operation metrics, and
        SolidWorks application responsiveness.

        Returns:
            AdapterHealth: The result produced by the operation.

        Example:
                            ```python
                            health = await adapter.health_check()
                            if health.healthy:
                                print(f"Adapter healthy, {health.success_count} operations completed")
                            else:
                                print(f"Adapter unhealthy: {health.error_count} errors")
                            ```
        """
        healthy = self.is_connected()

        # Support both callable COM method and property-style RevisionNumber.
        sw_version: str | None = None
        if self.swApp:
            sw_version = self._attempt(
                lambda: self._get_attr_or_call(self.swApp, "RevisionNumber")
            )

        # Try a simple operation to verify connection
        if healthy:
            healthy = sw_version is not None

        return AdapterHealth(
            healthy=healthy,
            last_check=datetime.now(),
            error_count=int(self._metrics["errors_count"]),
            success_count=int(
                self._metrics["operations_count"] - self._metrics["errors_count"]
            ),
            average_response_time=self._metrics["average_response_time"],
            connection_status="connected" if healthy else "disconnected",
            metrics={
                "adapter_type": "pywin32",
                "sw_version": sw_version or "Unknown",
                "current_model": self.currentModel.GetTitle()
                if self.currentModel
                else None,
            },
        )

    def _handle_com_operation(  # type: ignore[override]
        self,
        operation_name: str,
        operation_func: Callable[..., T],
        *operation_args: Any,
        **operation_kwargs: Any,
    ) -> AdapterResult[T]:
        """Helper to handle COM operations with error handling and timing.

        Wraps COM operations with comprehensive error handling, performance metrics, and
        standardized result formatting. All SolidWorks COM calls should use this.
        An outermost operation adds the seconds of each of its phases
        (:data:`TIMING_PHASES`) to the tool call being timed (:func:`timed_call`).

        Args:
            operation_name (str): The operation name value.
            operation_func (Callable[[], T]): The operation func value.

        Returns:
            AdapterResult[T]: The result produced by the operation.

        Example:
                            ```python
                            result = self._handle_com_operation(
                                "create_sketch",
                                lambda: self.swApp.ActiveDoc.SketchManager.InsertSketch(True)
                            )
                            if result.status == AdapterResultStatus.SUCCESS:
                                print("Sketch created successfully")
                            ```
        """
        owner = self._com_thread_id
        if owner is not None and threading.get_ident() != owner:
            # Using an STA-bound IDispatch from another thread fails with a
            # cryptic late-binding AttributeError (runbook #5); refuse clearly
            # before touching COM.
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=(
                    f"{operation_name} was called from thread "
                    f"{threading.current_thread().name!r}, but SolidWorks COM "
                    "objects belong to the thread that called connect()."
                ),
                execution_time=0.0,
            )
        # An operation run inside another is part of that one's closure.
        timing = _CALL_TIMING.get() if self._operation_depth == 0 else None
        clock = _PhaseClock()
        try:
            return self._guarded_com_operation(
                clock,
                operation_name,
                operation_func,
                *operation_args,
                **operation_kwargs,
            )
        finally:
            clock.stop()
            if timing is not None:
                timing.add_operation(operation_name, clock.phases)

    def _guarded_com_operation(
        self,
        clock: _PhaseClock,
        operation_name: str,
        operation_func: Callable[..., T],
        *operation_args: Any,
        **operation_kwargs: Any,
    ) -> AdapterResult[T]:
        """``_handle_com_operation`` past its thread check, with ``clock`` told each phase."""
        gap_mode = _settle_mode() == "gap"
        if gap_mode:
            # Wait out the last operation's settle gap before any COM
            # call, the checks below included (pitfall #26).
            _PACER.wait()
        clock.enter("pre_checks")

        # Only the outermost call keeps the window minimized and watches for
        # dialogs; operations that call other operations don't act twice.
        outermost = self._operation_depth == 0
        if outermost and self._solidworks_exited():
            # Every call on the old swApp would fail until the server
            # restarted; bind to the SolidWorks running now instead.
            recovered = self._session_coordinator.recover(operation_name, ran=False)
            if recovered is not None:
                return recovered
        if outermost and operation_name not in _DOCUMENT_CHOOSING_OPERATIONS:
            switched = self._active_document_switched(operation_name)
            if switched is not None:
                return switched
        if outermost:
            # A SolidWorks busy with someone else's long call would hold this
            # one for as long as that takes (1800 s, seen); refuse instead.
            busy = self._refuse_while_busy(operation_name)
            if busy is not None:
                return busy
            # A low-memory box can't be cancelled, and every command sent
            # past it opens another (28 stacked, 2026-12-19); send none.
            low = self._refuse_while_low_on_memory(operation_name)
            if low is not None:
                return low
            limits.begin(operation_name)
        keeper = self._keeper if outermost else None
        was_minimized = outermost and self._window_is_minimized()
        if keeper is not None and was_minimized:
            keeper.want(True)
        if keeper is not None:
            keeper.begin()
        focus = self._focus_to_return() if was_minimized else 0
        blocked = self._block_activation(
            was_minimized or (keeper is not None and keeper.wanted)
        )
        watchdog = self._arm_dialog_watchdog() if outermost else None
        # The user's Stage Manager keeps SolidWorks in its strip while this is
        # held (automation_signal); it touches no window.
        signal = getattr(self, "_automation_signal", None) if outermost else None
        if signal is not None:
            signal.begin(self._sw_process_id)
        self._operation_depth += 1
        clock.enter("closure")
        try:
            result = self._run_com_operation(
                operation_name, operation_func, *operation_args, **operation_kwargs
            )
        finally:
            clock.enter("post_checks")
            self._operation_depth -= 1
            if outermost:
                if operation_name in _SELECTION_CLEARING_OPERATIONS:
                    # A feature tool leaves nothing selected for the next one.
                    clear_selection(self, self.currentModel)
                limits.end()
                # Read as part of the operation, before its settle gap.
                self._remember_active_document()
            # After the timing in _run_com_operation, so execution_time stays
            # the call itself. In the default gap mode the next operation
            # waits out the gap; in after mode this sleeps, with the
            # watchdog still armed.
            if gap_mode:
                _PACER.mark(operation_name)
            else:
                clock.enter("pace")
                _settle_after(operation_name)
                clock.enter("post_checks")
            dialogs = watchdog.disarm() if watchdog is not None else []
            if outermost:
                self._keep_minimized(
                    was_minimized or (keeper is not None and keeper.wanted), focus
                )
            if blocked and self._window is not None:
                self._window.allow_activation()
            if keeper is not None:
                keeper.end()
            if signal is not None:
                signal.end()
        if dialogs:
            return self._dialog_result(operation_name, dialogs, result)
        if outermost and result.is_error and self._solidworks_exited(probe=True):
            recovered = self._session_coordinator.recover(operation_name, ran=True)
            if recovered is not None:
                return recovered
        if outermost and result.is_error:
            self._refresh_disconnected_model(result)
        return result

    def _refresh_disconnected_model(self, result: AdapterResult[Any]) -> None:
        """Replace a ``currentModel`` whose COM object has disconnected.

        SolidWorks is still running (the checks above found no exit), but the
        call failed with ``RPC_E_DISCONNECTED``: a proxy whose object is gone,
        such as a document closed since, or one of a SolidWorks the server
        reconnected away from. When ``currentModel`` is that proxy (reading
        its title fails the same way), the document handles are dropped, the
        active document is read fresh, and the error says to retry.

        Args:
            result: The failed operation's result; its ``error`` is extended.
        """
        match = _HRESULT_TEXT.search(str(result.error or ""))
        if match is None or int(match.group(1)) != _RPC_E_DISCONNECTED:
            return
        model = self.currentModel
        if model is None:
            return
        _, error = self._attempt_with_error(
            lambda: self._get_attr_or_call(model, "GetTitle")
        )
        if _hresult_of(error) != _RPC_E_DISCONNECTED:
            return
        coordinator = self._session_coordinator
        coordinator.forget_documents()
        active = coordinator.adopt_active_document()
        now = (
            f"the active document, {self._document_label(self._last_active_document)}"
            if active is not None
            else "no document, none being open"
        )
        result.error = (
            f"{result.error}. The document this server was working on had "
            "disconnected (it was closed, or SolidWorks was restarted); the "
            f"server now works on {now}. Retry the call."
        )

    def _refuse_while_busy(self, operation_name: str) -> AdapterResult[Any] | None:
        """Refuse an operation while SolidWorks doesn't answer its window.

        Asks the frame window through Win32 only (``SolidWorksWindow.is_responding``),
        waiting up to ``SOLIDWORKS_MCP_BUSY_WAIT_SECONDS`` for a SolidWorks
        busy with a long call to finish.

        Args:
            operation_name: The operation about to run.

        Returns:
            The ``solidworks_busy`` error to return instead of running it, or
            ``None`` to run it (also when the window isn't known).
        """
        window = self._window
        if window is None:
            return None
        budget = limits.busy_wait_seconds()
        # A window that can't be asked counts as answering: the check must
        # never be what stops a call.
        waited = limits.wait_until_responsive(
            lambda: bool(self._attempt(window.is_responding, default=True)), budget
        )
        if waited is not None:
            if waited >= 1.0:
                logger.info(
                    "SolidWorks answered after {:.1f} s; running {}",
                    waited,
                    operation_name,
                )
            return None
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error=(
                f"SolidWorks is busy: it has not answered for {budget:.0f} s "
                f"(SOLIDWORKS_MCP_BUSY_WAIT_SECONDS), so {operation_name} was not "
                "run. A long operation is still running in it: an earlier call, "
                "another program, or the user. Wait for it to finish and retry."
            ),
            execution_time=budget,
        )

    def _refuse_while_low_on_memory(
        self, operation_name: str
    ) -> AdapterResult[Any] | None:
        """Refuse an operation while SolidWorks shows its low-memory box.

        "Your system is running critically low on committed memory... Do you
        want to continue?" (``SOLIDWORKS Design``, Yes and No) doesn't close
        on Esc or ``WM_CLOSE``, so the dialog watchdog can't cancel it, and
        SolidWorks opens one more for every command it refuses: 28 were
        stacked on 2026-12-19. Found through Win32 (and UI Automation for its
        text) only when a modal dialog has disabled SolidWorks' frame
        (``dialogs.low_memory_dialog``); no COM call is made.

        Args:
            operation_name: The operation about to run.

        Returns:
            The ``solidworks_low_memory`` error quoting the box, with it in
            ``data.dialog``; or ``None`` to run the operation.
        """
        window = self._window
        if window is None:
            return None
        info = self._attempt(
            lambda: low_memory_dialog(window, window._user32, read_accessible)
        )
        if info is None:
            return None
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error=(
                f"SolidWorks is low on memory and is showing {info.summary()}, "
                f"so {operation_name} was not run: the server can't cancel that "
                "box, and each command sent now opens another. Answer it in "
                "SolidWorks (No is what SolidWorks recommends), free memory by "
                "closing documents or other programs, or restarting SolidWorks, "
                "and retry."
            ),
            data={"dialog": info.to_dict()},
            execution_time=0.0,
        )

    def _solidworks_exited(self, *, probe: bool = False) -> bool:
        """Whether the SolidWorks this adapter connected to has exited.

        With its frame window known this needs no COM: the window is gone,
        or now belongs to another process. Without one, only ``probe`` (used
        after a failed operation) can tell, by reading ``RevisionNumber``: a
        SolidWorks that has exited answers with an RPC error.

        Args:
            probe: Whether a COM call may be made to find out.

        Returns:
            bool: True when it has exited (or an earlier reconnect found no
            SolidWorks to bind to).
        """
        if self._solidworks_lost:
            return True
        if self.swApp is None:
            return False
        window = self._window
        if window is not None and self._sw_process_id:
            return not window.available or window.process_id() != self._sw_process_id
        if not probe:
            return False
        app = self.swApp
        _, error = self._attempt_with_error(
            lambda: self._get_attr_or_call(app, "RevisionNumber")
        )
        return _hresult_of(error) in _SOLIDWORKS_GONE

    def _document_key(self, document: Any) -> tuple[str, str] | None:
        """``(path, title)`` naming a document; ``None`` for no document.

        A value that can't be read as text is left empty, so two documents
        that can't be told apart compare equal.
        """
        if document is None:
            return None
        path = self._attempt(lambda: self._get_attr_or_call(document, "GetPathName"))
        title = self._attempt(lambda: self._get_attr_or_call(document, "GetTitle"))
        return (
            os.path.normcase(path.strip()) if isinstance(path, str) else "",
            title.strip() if isinstance(title, str) else "",
        )

    def _active_document_key(self) -> tuple[str, str] | None:
        """The key of the document SolidWorks has active now."""
        app = self.swApp
        return self._document_key(
            self._attempt(lambda: getattr(app, "ActiveDoc", None))
        )

    def _remember_active_document(self) -> None:
        """Note the active document as an outermost operation ends."""
        if self.swApp is None:
            return
        self._last_active_document = self._active_document_key()
        self._active_document_seen = True
        self._record_session_document()

    def _record_session_document(self) -> None:
        """Record this session's document in the register when it changes.

        When another live MCP server drives the same SolidWorks on the same
        document, the next reply carries a warning (``take_document_notice``).
        """
        key = self._last_active_document
        if key == self._recorded_document:
            return
        self._recorded_document = key
        try:
            self._sessions.record(self._sw_process_id, key)
            others = self._sessions.others_on(self._sw_process_id, key)
        except Exception as exc:  # the register must never fail a call
            logger.debug("Session register unavailable: {}", exc)
            return
        self._document_notice = shared_document_notice(
            self._document_label(key), others
        )

    def take_document_notice(self) -> str | None:
        """The warning about another MCP server on this document, once."""
        notice, self._document_notice = self._document_notice, None
        return notice

    @staticmethod
    def _document_label(key: tuple[str, str] | None) -> str:
        """How a message names the document ``key`` (from ``_document_key``)."""
        if key is None:
            return "no document"
        path, title = key
        name = title or os.path.basename(path)
        return f"'{name}'" if name else "an unnamed document"

    def _active_document_switched(
        self, operation_name: str
    ) -> AdapterResult[Any] | None:
        """Refuse an operation when someone else switched the active document.

        Several tools act on SolidWorks' active document, and some adopt it
        as ``currentModel``. When the user or another program (another MCP
        client driving the same SolidWorks) activates a different document
        between this session's calls, the next call would change their
        document instead of this session's. A live test from one session
        added features to another session's open part that way (2026-11-10).

        Only after a call has ended (so the active document then is known)
        and while this session has a document of its own; a session with
        none takes whatever is active, as before.

        Args:
            operation_name: The operation about to run.

        Returns:
            The error to return instead of running it, or ``None`` to run it.
        """
        if not self._active_document_seen or self.currentModel is None:
            return None
        if self.swApp is None:
            return None
        active = self._active_document_key()
        if active == self._last_active_document:
            return None
        working_on = self._document_label(self._document_key(self.currentModel))
        now = (
            f"it is now {self._document_label(active)}"
            if active is not None
            else "no document is active now"
        )
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error=(
                f"SolidWorks' active document changed between calls ({now}), "
                f"so {operation_name} was not run: the user or another program "
                f"switched it, and this session was working on {working_on}. "
                f"Retry with document {working_on} to go on with it (or call "
                "activate_document), or with the other document if that is the "
                "one to work on."
            ),
            execution_time=0.0,
        )

    def _run_com_operation(
        self,
        operation_name: str,
        operation_func: Callable[..., T],
        *operation_args: Any,
        **operation_kwargs: Any,
    ) -> AdapterResult[T]:
        """Run one COM operation, timing it and turning exceptions into results."""
        start_time = time.time()

        try:
            result = operation_func(*operation_args, **operation_kwargs)
            execution_time = time.time() - start_time
            self.update_metrics(execution_time, True)
            return AdapterResult(
                status=AdapterResultStatus.SUCCESS,
                data=result,
                execution_time=execution_time,
            )
        except pywintypes.com_error as e:
            execution_time = time.time() - start_time
            self.update_metrics(execution_time, False)
            # Full traceback goes to the log file; the returned error string is
            # necessarily flattened (runbook item #5). Without this, a
            # late-binding AttributeError surfaces only as "Error in <op>: ..."
            # with no way to see where it came from.
            logger.exception("COM operation {} failed", operation_name)
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=f"COM error in {operation_name}: {e}",
                execution_time=execution_time,
            )
        except Exception as e:
            execution_time = time.time() - start_time
            self.update_metrics(execution_time, False)
            if isinstance(e, LookupError):
                # An expected answer ("no feature named X"), not a fault:
                # one line, no traceback.
                logger.warning("Operation {} found nothing: {}", operation_name, e)
            else:
                logger.exception("Operation {} failed", operation_name)
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=f"Error in {operation_name}: {e}",
                execution_time=execution_time,
            )

    def _attach_window(self, app: Any) -> SolidWorksWindow | None:
        """Bind to the connected SolidWorks' frame window (``IFrame.GetHWnd``).

        The handle comes from this SolidWorks, so a second SolidWorks on the
        machine is never touched.

        Args:
            app: The live ``SldWorks.Application`` COM object.

        Returns:
            The window, or ``None`` when the handle can't be read.
        """
        frame = self._attempt(lambda: self._get_attr_or_call(app, "Frame"))
        hwnd = (
            self._attempt(lambda: int(self._get_attr_or_call(frame, "GetHWnd")))
            if frame is not None
            else None
        )
        self._window = SolidWorksWindow(hwnd) if hwnd else None
        self._keeper = keeper_for(self._window) if self._window is not None else None
        return self._window

    def _window_state(self) -> str:
        """The SolidWorks window's state, ``unknown`` without a handle."""
        return self._window.state() if self._window is not None else "unknown"

    async def set_window_state(self, state: str) -> AdapterResult[dict[str, Any]]:
        """Minimize or restore the SolidWorks window (Win32 only, no COM).

        Minimizing doesn't leave SolidWorks in the foreground; restoring brings
        it up for the user. A window minimized this way stays minimized
        through later operations (see ``_keep_minimized``).

        Args:
            state: ``minimize`` or ``restore``.

        Returns:
            AdapterResult[dict[str, Any]]: ``window_state`` afterwards.
        """
        if state not in ("minimize", "restore"):
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=f"Unknown window state {state!r}; use minimize or restore",
            )
        window = self._window
        if window is None or not window.available:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error="The SolidWorks window is not available (not connected)",
            )
        if state == "minimize":
            focus = self._focus_to_return()
            window.minimize(focus_to=focus)
            if self._keeper is not None:
                self._keeper.want(_keep_minimized_enabled())
        else:
            if self._keeper is not None:
                self._keeper.want(False)
            window.allow_activation()
            window.restore()
        return AdapterResult(
            status=AdapterResultStatus.SUCCESS,
            data={"window_state": window.state()},
        )

    def _window_is_minimized(self) -> bool:
        """Whether keeping the window minimized applies right now."""
        return (
            self._window is not None
            and _keep_minimized_enabled()
            and self._window.is_minimized()
        )

    def _block_activation(self, minimized_wanted: bool) -> bool:
        """Stop SolidWorks activating itself during one operation.

        Taking the focus back after SolidWorks grabbed it was too late: a
        window manager that switches on ``EVENT_SYSTEM_FOREGROUND`` (the
        user's Stage Manager) flipped to SolidWorks and back (2026-11-10).
        ``WS_EX_NOACTIVATE`` on the frame stops the grab (see
        ``SolidWorksWindow.block_activation``). Only while SolidWorks is meant
        to stay minimized and the user is in another program, and only for
        the operation; ``SOLIDWORKS_MCP_BLOCK_ACTIVATION=0`` turns it off.

        Args:
            minimized_wanted: Whether SolidWorks is meant to stay minimized.

        Returns:
            Whether activation was blocked here (and must be allowed again).
        """
        window = self._window
        if (
            not minimized_wanted
            or window is None
            or not _keep_minimized_enabled()
            or not _block_activation_enabled()
            or window.foreground_is_solidworks()
        ):
            return False
        return window.block_activation()

    def _focus_to_return(self) -> int:
        """The window to give the focus back to after the operation.

        The current foreground window, remembered; or, when SolidWorks already
        has the focus (an earlier operation took it - a minimized SolidWorks
        can't get it from the user), the window remembered last time. One tool
        can run several operations, so this outlives a single operation.
        """
        if self._window is None:
            return 0
        if not self._window.foreground_is_solidworks():
            self._user_focus = self._window.foreground_window()
            if self._keeper is not None:
                self._keeper.user_focus = self._user_focus
        elif not self._user_focus and self._keeper is not None:
            self._user_focus = self._keeper.user_focus
        return self._user_focus

    def _keep_minimized(self, was_minimized: bool, focus: int = 0) -> None:
        """Undo what SolidWorks did to a window that was minimized.

        ``NewDocument`` and activating an assembly restore a minimized
        SolidWorks and take the foreground; it keeps the foreground even once
        minimized again (measured on SW 2026 SP4.1). So: minimize it again,
        then give the focus back to ``focus``, the window that had it.

        Args:
            was_minimized: Whether the window was minimized when the
                operation started.
            focus: The window that had the focus then (``0``: none to return).
        """
        window = self._window
        if not was_minimized or window is None or not _keep_minimized_enabled():
            return
        if window.has_modal_dialog():
            # Minimizing would hide the dialog from the watchdog and the user;
            # the keeper minimizes once it has gone.
            return
        if not window.is_minimized():
            logger.debug("SolidWorks restored its window; minimizing it again")
            window.minimize(focus_to=focus)
        if focus and window.foreground_is_solidworks():
            if not window.give_focus_to(focus):
                # SolidWorks is still busy with the new document; retry off
                # the COM thread (Win32 calls only) instead of waiting here.
                window.give_focus_back_soon(focus)

    def _arm_dialog_watchdog(self) -> DialogWatchdog | None:
        """Start watching for blocking dialogs, when there is a window to watch."""
        timeout = _dialog_timeout_seconds()
        if self._window is None or timeout <= 0:
            return None
        watchdog = DialogWatchdog(
            self._window, timeout, on_unanswerable=self._show_unanswerable_dialog
        )
        watchdog.arm()
        return watchdog

    def _show_unanswerable_dialog(self, info: DialogInfo) -> None:
        """Bring SolidWorks up so the user can answer a dialog that won't cancel."""
        logger.warning(
            "SolidWorks dialog {} could not be cancelled; restoring the window "
            "so it can be answered",
            info.summary(),
        )
        if self._window is not None:
            self._window.allow_activation()
            self._window.restore()

    @staticmethod
    def _dialog_result(
        operation_name: str, dialogs: list[DialogInfo], result: AdapterResult[Any]
    ) -> AdapterResult[Any]:
        """The error an operation returns after SolidWorks showed a dialog."""
        info = dialogs[0]
        if info.handed_to_user:
            outcome = "could not cancel it, so SolidWorks was brought up to answer it"
        elif info.closed:
            outcome = "cancelled it"
        else:
            outcome = "asked it to cancel, but it was still open"
        data: dict[str, Any] = {"dialog": info.to_dict()}
        if len(dialogs) > 1:
            data["dialogs"] = [d.to_dict() for d in dialogs]
        if result.is_error and result.error:
            data["operation_error"] = result.error
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error=(
                f"SolidWorks showed a dialog during {operation_name}, "
                f"{info.summary()}; the server {outcome}."
            ),
            data=data,
            execution_time=result.execution_time,
        )

    def pace_before_com(self) -> None:
        """Wait out the settle gap before an adapter method touches COM.

        ``_handle_com_operation`` waits before its closure, but some methods
        make COM calls before reaching it (re-reading ``ActiveDoc``, flagging
        a dispatch). The circuit breaker calls this as each adapter method
        starts so those calls keep the gap too. A no-op in
        ``SOLIDWORKS_MCP_SETTLE_MODE=after``, where the previous operation
        already slept. The wait counts as ``pace`` in the tool call being
        timed (:func:`timed_call`).
        """
        if _settle_mode() != "gap":
            return
        started = time.perf_counter()
        _PACER.wait()
        timing = _CALL_TIMING.get()
        if timing is not None:
            timing.add_pace(time.perf_counter() - started)

    def _attempt(
        self, operation: Callable[[], T], default: T | None = None
    ) -> T | None:
        """Build internal attempt.

        Keep non-critical fallback handling in one place instead of scattering broad try/except
        blocks throughout operation code.

        Args:
            operation (Callable[[], T]): Callable object executed by the helper.
            default (T | None): Fallback value returned when the operation fails. Defaults to
                                None.

        Returns:
            T | None: The result produced by the operation.
        """
        if self._keeper is not None:
            # Most COM calls outside _handle_com_operation come through here;
            # SolidWorks restoring itself right after one is not the user.
            self._keeper.activity()
        try:
            return operation()
        except Exception:
            return default

    def _attempt_with_error(
        self, operation: Callable[[], T]
    ) -> tuple[T | None, Exception | None]:
        """Build internal attempt with error.

        Args:
            operation (Callable[[], T]): Callable object executed by the helper.

        Returns:
            tuple[T | None, Exception | None]: A tuple containing the resulting values.
        """
        try:
            return operation(), None
        except Exception as exc:
            return None, exc

    def _get_attr_or_call(self, obj: Any, attr_name: str) -> Any:
        """Read COM attribute exposed as a property or zero-arg method.

        Args:
            obj (Any): The obj value.
            attr_name (str): The attr name value.

        Returns:
            Any: The result produced by the operation.
        """
        attr = getattr(obj, attr_name, None)
        return attr() if callable(attr) else attr

    def _get_feature_id(self, feature: Any) -> str:
        """Extract a stable string feature ID from COM feature objects.

        Some SolidWorks COM bindings return an int-like value from GetID(), while others return
        a .NET object exposing ToString().

        Args:
            feature (Any): The feature value.

        Returns:
            str: The resulting text value.
        """
        feature_id_getter = getattr(feature, "GetID", None)
        feature_id_value = (
            feature_id_getter() if callable(feature_id_getter) else feature_id_getter
        )
        to_string = getattr(feature_id_value, "ToString", None)
        return str(to_string() if callable(to_string) else feature_id_value)

    def _reset_sketch_entity_registry(self) -> None:
        """Clear transient sketch entity handles tracked for dimensioning."""
        self._sketch_geometry.reset_registry()

    def _register_sketch_entity(self, prefix: str, entity: Any) -> str:
        """Store sketch entity COM handle and return a stable entity identifier."""
        return self._sketch_geometry.register_entity(prefix, entity)

    def _select_sketch_entity(self, entity: Any, append: bool) -> bool:
        """Select a sketch entity using compatible COM select methods."""
        return self._sketch_geometry.select_entity(entity, append)

    def _set_display_dimension_value(self, display_dim: Any, value_mm: float) -> None:
        """Set created display dimension to the requested value in meters."""
        self._sketch_geometry.set_display_dimension_value(display_dim, value_mm)

    def _set_view_orientation(
        self, target_doc: Any, orientation: str, view_const: int
    ) -> bool:
        """Set SolidWorks view orientation with graceful fallback.

        ShowNamedView2 can fail for assemblies with lightweight components,
        but screenshot can still succeed with current view. Logs warning on failure.

        Args:
            target_doc: SolidWorks model document
            orientation: Orientation name (for logging)
            view_const: SolidWorks view constant (1-9)

        Returns:
            bool: Whether ShowNamedView2 ran; False (logged) keeps the current view.
        """
        try:
            target_doc.ShowNamedView2("", view_const)
        except Exception as exc:
            logger.warning(
                "[pywin32.export_image] ShowNamedView2({}) failed ({}), "
                "continuing with current view",
                orientation,
                exc,
            )
            return False
        return True

    def _zoom_to_box(self, target_doc: Any, box_mm: list[float]) -> list[float] | None:
        """Zoom the view to a box of the model, two corners in mm (``ViewZoomTo2``).

        ``ViewZoomTo2`` takes view coordinates, so the box is turned into the
        view's first (``zoom_box.in_view``); when the view's orientation
        can't be read it is passed as given, which is right in the front view.

        Returns:
            list[float] | None: The box zoomed to in view coordinates, mm, or
            None when it was passed in model coordinates.

        Raises:
            Exception: When SolidWorks refuses the zoom; the picture is not
                taken rather than taken at the wrong zoom.
        """
        self._redraw(target_doc)
        viewed = zoom_box.in_view(self, target_doc, box_mm)
        if viewed is None:
            logger.warning(
                "[export_image] The view's orientation can't be read; zoom box "
                "passed in model coordinates"
            )
        x1, y1, z1, x2, y2, z2 = (
            viewed if viewed is not None else tuple(float(v) / 1000.0 for v in box_mm)
        )
        target_doc.ViewZoomTo2(x1, y1, z1, x2, y2, z2)
        self._redraw(target_doc)
        if viewed is None:
            return None
        return [round(v * 1000.0, 6) + 0.0 for v in viewed]

    def _zoom_to_fit(self, target_doc: Any) -> bool:
        """Redraw, zoom the model to fit its viewport, and redraw again.

        The member is ``ViewZoomtofit2`` (lower-case "tofit"). The old
        ``ViewZoomToFit2`` spelling is not in the type library's method map,
        so late binding resolved it as a property read and then raised on the
        call, and the ``IModelView.ZoomToFit`` fallback does not exist at
        all. Exports of a reopened part used to come out a few pixels tall;
        redrawing before the zoom fits it to the current view, and with this
        sequence a closed-and-reopened part exported framed as before
        (checked live on SW 2026). ``ViewZoomtofit`` is tried when the ``2``
        variant fails.

        Args:
            target_doc: SolidWorks model document

        Returns:
            bool: Whether a zoom call succeeded. ``False`` (logged) when both
            failed, so the picture may be zoomed out.
        """
        self._attempt(
            lambda: sw_type_info.flag_members(
                target_doc, "GraphicsRedraw2", "ViewZoomtofit2", "ViewZoomtofit"
            )
        )
        self._attempt(lambda: target_doc.GraphicsRedraw2())
        zoomed = True
        try:
            target_doc.ViewZoomtofit2()
        except Exception:
            try:
                target_doc.ViewZoomtofit()
            except Exception as exc:
                zoomed = False
                logger.warning(
                    "[pywin32.export_image] ViewZoomtofit failed ({}), "
                    "screenshot may be zoomed out",
                    exc,
                )
        self._attempt(lambda: target_doc.GraphicsRedraw2())
        return zoomed

    def _redraw(self, target_doc: Any) -> None:
        """Redraw the graphics area without moving the view.

        What ``export_image`` does instead of :meth:`_zoom_to_fit` when it
        keeps the view (``current``, or ``zoom_to_fit`` false): no zoom and no
        turn, so the picture shows the view as the user, or an earlier call,
        left it. ``GraphicsRedraw2`` only repaints the view.

        Args:
            target_doc: SolidWorks model document
        """
        self._attempt(lambda: sw_type_info.flag_members(target_doc, "GraphicsRedraw2"))
        self._attempt(lambda: target_doc.GraphicsRedraw2())

    def _save_screenshot_sized(
        self, target_doc: Any, resolved_path: str, width: int, height: int
    ) -> bool:
        """Write a ``width`` x ``height`` image of the view via ``IModelDoc2.SaveBMP``.

        ``SaveBMP`` is the only call that takes a pixel size (an earlier
        ``SaveBitmapWithVariableSize`` is not a SolidWorks API, so every export
        fell through to ``SaveAs3`` at the window's size). It keeps the
        window's framing, so it renders at the window's aspect (see
        :meth:`_window_aspect`) inside the requested size, and the picture is
        padded out to that size; rendering straight at a narrower aspect
        cropped the zoomed-to-fit model. It writes BMP only, so the output is
        converted from a temporary BMP next to it.

        Args:
            target_doc: SolidWorks model document
            resolved_path: Full path where to save image
            width: Image width in pixels
            height: Image height in pixels

        Returns:
            True when the image was written at the requested size; False to
            fall back (unsupported extension, ``SaveBMP`` failed, or JPEG
            without Pillow).
        """
        stem, suffix = os.path.splitext(resolved_path)
        if suffix.lower() not in (".bmp", ".png", ".jpg", ".jpeg"):
            return False
        aspect = self._window_aspect(target_doc)
        render_w, render_h = (
            bitmap.fit_aspect(width, height, aspect) if aspect else (width, height)
        )
        bmp_path = stem + ".sizing.bmp"
        self._attempt(lambda: sw_type_info.flag_members(target_doc, "SaveBMP"))
        written = self._attempt(
            lambda: target_doc.SaveBMP(bmp_path, render_w, render_h), default=False
        )
        if not written or not os.path.exists(bmp_path):
            logger.debug("[pywin32.export_image] SaveBMP wrote nothing")
            return False
        try:
            bitmap.convert_bmp(bmp_path, resolved_path, size=(width, height))
        except (ImportError, ValueError) as exc:
            logger.debug("[pywin32.export_image] BMP conversion failed: {}", exc)
            return False
        finally:
            os.remove(bmp_path)
        return True

    def _window_aspect(self, target_doc: Any) -> float | None:
        """Width / height of the document's graphics window, or ``None``.

        Read from ``IModelView.FrameWidth`` / ``FrameHeight`` on
        ``ActiveView``; ``None`` when either is unreadable or not positive.
        """
        view = self._attempt(lambda: target_doc.ActiveView)
        size = [
            self._attempt(lambda name=name: int(getattr(view, name)))
            for name in ("FrameWidth", "FrameHeight")
        ]
        if not all(isinstance(v, int) and v > 0 for v in size):
            return None
        return size[0] / size[1]

    def _save_screenshot_with_saveas3(
        self, target_doc: Any, resolved_path: str
    ) -> None:
        """Final fallback: SaveAs3 with image extension for screenshot.

        SolidWorks determines export format from file extension (.png, .jpg, .bmp, etc.).
        This path works on all SolidWorks versions without needing COM vtable access.

        Args:
            target_doc: SolidWorks model document
            resolved_path: Full path where to save image

        Raises:
            RuntimeError: If SaveAs3 fails or file is not created.
        """
        try:
            target_doc.SaveAs3(resolved_path, 0, _EXPORT_OPTIONS)
            if os.path.exists(resolved_path):
                return
        except Exception as exc:
            logger.debug(
                "[pywin32.export_image] SaveAs3 failed: {}",
                exc,
            )

        raise RuntimeError(f"All screenshot methods failed for {resolved_path}")

    def _document_identity(self, document: Any) -> tuple[str | None, str | None]:
        """Return normalized path and title for a SolidWorks document.

        Args:
            document: SolidWorks document COM object.

        Returns:
            Tuple of normalized absolute path and title, either may be ``None``.
        """
        return self._document_routing.document_identity(document)

    def _resolve_export_target_doc(self) -> Any:
        """Choose the document that export operations should target.

        Prefer the adapter's tracked model. Use ``ActiveDoc`` only when it is the same
        document, which preserves the typed COM surface without exporting a different
        SolidWorks window that happens to be active.
        """
        return self._document_routing.resolve_export_target_doc()

    async def export_image(self, payload: dict) -> AdapterResult[dict]:
        """Export a screenshot of the current model to a PNG/JPG file.

        Payload keys (matching ExportImageInput): file_path (str): Output path including
        extension. format_type (str): "png" or "jpg". Default "png". width (int): Pixel width.
        Default 1280. height (int): Pixel height. Default 720. view_orientation (str): "front" |
        "top" | "right" | "isometric" | "current". zoom_to_fit (bool | None): Zoom so the
        model fills the view; ``None`` (default) zooms for every orientation but
        "current", which keeps the view exactly as it is (no turn, no zoom).
        section (dict | None): ``{plane, offset_mm, reverse}`` cuts the model on
        that plane for this picture only (``section_view``): the plane is found
        before anything changes, and the section is taken off again in the
        ``finally``, the picture taken or not. The reply's ``section`` is the
        section as applied, with ``removed``. view_direction (list | None):
        look from this model direction, with ``up`` (or ``up_axis``) shown
        upward, through ``IModelView.Orientation3`` (``view_orientation``).
        up_axis ("y" | "z"): "z" turns a standard view so the model's +Z is
        up (``view_orientation.turn_z_up``). hide_components (list | None):
        components of an assembly hidden for this picture only
        (``component_visibility``), found before anything changes and shown
        again in the ``finally``; the reply's ``hidden_components`` says
        whether each was ``restored``.

        Args:
            payload (dict): The payload value.

        Returns:
            AdapterResult[dict]: The result produced by the operation.

        Raises:
            RuntimeError: If the operation cannot be completed.
        """
        if not self.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )
        if not self.swApp:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="SolidWorks not connected"
            )

        orientation = str(payload.get("view_orientation", "current")).lower()
        file_path = payload.get("file_path", "")
        width = int(payload.get("width", 1280))
        height = int(payload.get("height", 720))
        zoom = payload.get("zoom_to_fit")
        # A turned view (named or from a direction) zooms to fit by default.
        turned = orientation != "current" or payload.get("view_direction") is not None
        zoom_to_fit = turned if zoom is None else bool(zoom)
        hide = list(payload.get("hide") or [])
        zoom_box = payload.get("zoom_box_mm")
        # A section view for this picture only: {plane, offset_mm, reverse}.
        section = payload.get("section") or None
        unknown = visibility.unknown_types(hide)
        if unknown:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=f"Unknown display type(s) to hide: {', '.join(unknown)}",
            )
        # A view from a direction is computed here; a Z-up standard view is
        # read from SolidWorks once it shows the view. Bad input takes no picture.
        up_axis = str(payload.get("up_axis") or "y").lower()
        try:
            custom_rows = view_matrix.picture_rows(
                orientation, payload.get("view_direction"), payload.get("up"), up_axis
            )
        except ValueError as exc:
            return AdapterResult(status=AdapterResultStatus.ERROR, error=str(exc))
        hide_components = list(dict.fromkeys(payload.get("hide_components") or []))

        # swStandardViews_e for ShowNamedView2, by orientation name.
        _VIEW_CONSTANTS = view_matrix.STANDARD_VIEW_IDS

        def _screenshot_operation() -> dict:
            """Build internal screenshot operation.

            Returns:
                dict: A dictionary containing the resulting values.

            Raises:
                RuntimeError: If the operation cannot be completed.
            """

            import os as _os

            from .solidworks import component_visibility, section_view

            resolved = _os.path.abspath(file_path)
            _os.makedirs(_os.path.dirname(resolved), exist_ok=True)

            target_doc = self._resolve_export_target_doc()
            # Found before anything changes: an unknown plane takes no picture.
            section_plane = (
                section_view.find_plane(
                    self, target_doc, str(section.get("plane") or "")
                )
                if section
                else None
            )
            # ... nor does a component that isn't there, or a part.
            if hide_components and (
                self._attempt(lambda: self._get_attr_or_call(target_doc, "GetType"))
                != 2  # swDocASSEMBLY
            ):
                raise LookupError(
                    "hide_components needs an assembly; the document to picture "
                    "isn't one, so no picture was taken."
                )
            to_hide = (
                component_visibility.find(self, target_doc, hide_components)
                if hide_components
                else {}
            )
            # A top or bottom view's model size, so the tool can say when a
            # part lying flat in XY (modelled Z-up) is shown from its side.
            size = (
                model_size_mm(self, target_doc)
                if custom_rows is None
                and orientation in ("top", "bottom")
                and up_axis == "y"
                else None
            )

            # Activate target_doc's own MDI window before capturing. Without
            # this, the screenshot renders whatever document
            # window is currently frontmost in the SW frame -- which can be
            # a completely different open document if the user has clicked
            # around in SolidWorks since -- even though it's called on the
            # correct target_doc COM object. See com-api-pitfalls.md #21.
            _, target_title = self._document_identity(target_doc)
            if target_title:
                activate_doc(self, self.swApp, target_title, document=target_doc)

            # Focus a visible SolidWorks so the viewport is current. Not a
            # minimized one: SetFocus would take the user's keyboard focus, and
            # SaveBMP renders the model while minimized (measured on SW 2026
            # SP4.1, keep-solidworks-minimized probe).
            if not self._window_is_minimized():
                self._attempt(lambda: self.swApp.Frame.SetFocus())  # type: ignore[union-attr]

            # Planes, sketches and the like hidden for the picture only.
            hidden = (
                visibility.set_display_types(self, hide, False, model=target_doc)
                if hide
                else {}
            )
            # The section as applied; the finally below takes it off again and
            # records that in this same dict, which the reply carries.
            applied_section: dict[str, Any] | None = None
            # Components hidden so far, one at a time, for the finally to show.
            hidden_now: list[dict[str, Any]] = []
            hidden_components: list[dict[str, Any]] = []
            view_turned: dict[str, Any] | None = None
            pane_hidden: Any = None
            try:
                if to_hide:
                    component_visibility.apply(
                        self, target_doc, to_hide, False, hidden_now
                    )

                # Set view orientation if requested: a direction to look from,
                # or a standard view, then turned Z-up when asked.
                if custom_rows is not None:
                    view_turned = view_orientation.turn(self, target_doc, custom_rows)
                elif orientation != "current" and orientation in _VIEW_CONSTANTS:
                    view_const = _VIEW_CONSTANTS[orientation]
                    shown = self._set_view_orientation(
                        target_doc, orientation, view_const
                    )
                    if up_axis == "z":
                        # Turning whatever view is left would picture the
                        # model from a side nobody asked for.
                        if not shown:
                            raise RuntimeError(
                                f"SolidWorks didn't show the {orientation} view, "
                                "so it couldn't be turned Z-up; no picture was taken."
                            )
                        view_turned = view_orientation.turn_z_up(self, target_doc)

                if section_plane is not None:
                    applied_section = section_view.apply(
                        self, target_doc, section_plane, section
                    )

                # Zoom to fit so the model fills the viewport before capture;
                # "current" keeps the view as it is (a close-up stays one).
                view_box = None
                if zoom_box is not None or zoom_to_fit:
                    # The pane would shift the framing (feature_pane).
                    pane_hidden = feature_pane.hide(self, target_doc)
                if zoom_box is not None:
                    view_box = self._zoom_to_box(target_doc, zoom_box)
                    zoomed = False
                elif zoom_to_fit:
                    zoomed = self._zoom_to_fit(target_doc)
                else:
                    self._redraw(target_doc)
                    zoomed = False

                # Remove any pre-existing file so SolidWorks never shows the
                # "already exists — replace?" confirmation dialog.
                if _os.path.exists(resolved):
                    _os.remove(resolved)

                # SaveBMP at the requested size; SaveAs3 (window size) otherwise.
                saved = self._save_screenshot_sized(target_doc, resolved, width, height)
                if not saved:
                    self._save_screenshot_with_saveas3(target_doc, resolved)
                    saved = _os.path.exists(resolved)

                if not saved:
                    raise RuntimeError(
                        f"All screenshot methods produced no output for {resolved}"
                    )

                # Report the size actually written, not the one asked for: the
                # SaveAs3 fallback ignores width/height.
                pixels = bitmap.image_size(resolved)
                return {
                    "file_path": resolved,
                    "format": _os.path.splitext(resolved)[1].lstrip(".").upper()
                    or "PNG",
                    "dimensions": f"{pixels[0]}x{pixels[1]}" if pixels else "unknown",
                    "requested_dimensions": f"{width}x{height}",
                    "view": "custom" if custom_rows is not None else orientation,
                    "up_axis": up_axis,
                    **({"model_size_mm": size} if size else {}),
                    "view_axes": view_turned["axes"] if view_turned else None,
                    "zoomed_to_fit": zoomed,
                    "zoom_box_mm": list(zoom_box) if zoom_box is not None else None,
                    "zoom_box_view_mm": view_box,
                    "hidden": sorted(hidden),
                    # Filled by the finally, which runs before the reply leaves.
                    "hidden_components": hidden_components,
                    "section": applied_section,
                    "window_state": self._window_state(),
                }
            finally:
                feature_pane.show(self, pane_hidden)
                if applied_section is not None:
                    applied_section["removed"] = section_view.remove(self, target_doc)
                    if not applied_section["removed"]:
                        logger.warning(
                            "[export_image] The section on {} could not be removed",
                            applied_section["plane"],
                        )
                if hidden_now:
                    hidden_components.extend(
                        component_visibility.restore(
                            self, target_doc, to_hide, hidden_now
                        )
                    )
                if hidden:
                    visibility.restore_display_types(self, hidden, model=target_doc)

        return self._handle_com_operation("export_image", _screenshot_operation)

    def _prepare_stl_export_data(self) -> Any | None:
        """Prepare ISTLExportData for STL export with merged bodies option.

        Attempts to get and configure STL export settings from swApp.
        Returns None if swApp is unavailable or if COM operation fails.

        Returns:
            ISTLExportData object or None if unavailable/failed.
        """
        if self.swApp is None:
            return None

        try:
            # swExportDataFileType_e.swExportSTL = 2
            stl_data = self.swApp.GetExportFileData(2)
            if stl_data is None:
                return None

            # Configure for merged single-file export (best for assemblies)
            self._attempt(lambda: setattr(stl_data, "Merge", True))
            # swExportBodiesAs = 0 → swExportAsOneFile
            self._attempt(lambda: setattr(stl_data, "ExportBodiesAs", 0))

            return stl_data
        except Exception:
            return None

    def _save_stl_with_extension(
        self, ext: Any, stl_data: Any | None, resolved_path: str
    ) -> bool:
        """Attempt STL export using Extension.SaveAs2 with optional export data.

        ``IModelDocExtension.SaveAs2`` takes, in the SOLIDWORKS 2026 type
        library: ``Name`` (BSTR), ``Version`` and ``Options`` (long),
        ``ExportData`` (IDispatch), ``ReferencePrefixOrSuffixText`` (BSTR),
        ``AddTextAsPrefix`` (bool), then ``Errors`` and ``Warnings`` (by-ref
        long). It was called with ``None`` for the export data and the text
        and ``""`` for the flag: a Python ``None`` marshals as ``VT_NULL``,
        and the server log holds 97 ``(-2147352571, 'Type mismatch.', None,
        4)`` (argument 4, the export data), each followed by the ``SaveAs3``
        fallback. So no export data is a ``VARIANT(VT_DISPATCH, None)`` (the
        null ``SelectByID2``'s callout takes, runbook #11), the text ``""``,
        the flag ``False`` and the out-parameters by-ref longs.

        ``stl_data`` is tried first when there is one, then the null.

        Args:
            ext: Extension object from target document
            stl_data: Optional export data (``GetExportFileData``)
            resolved_path: Full path where to save STL file

        Returns:
            True if file was created, False otherwise.
        """

        def save_as(export_data: Any) -> None:
            ext.SaveAs2(
                resolved_path,
                0,  # swSaveAsVersion_e.swSaveAsCurrentVersion
                _EXPORT_OPTIONS,
                export_data,
                "",  # ReferencePrefixOrSuffixText: none
                False,  # AddTextAsPrefix
                _byref_long(0),  # Errors (out)
                _byref_long(0),  # Warnings (out)
            )

        try:
            try:
                save_as(_null_callout() if stl_data is None else stl_data)
            except Exception:
                if stl_data is None:
                    raise
                # The export data was refused: again without it.
                save_as(_null_callout())

            return os.path.exists(resolved_path)
        except Exception as exc:
            logger.warning(
                "[pywin32.export_file] Extension.SaveAs2 failed: {}",
                str(exc),
            )
            return False

    def _save_stl_with_fallback(self, target_doc: Any, resolved_path: str) -> None:
        """Fallback STL export using SaveAs3 if SaveAs2 didn't create file.

        Args:
            target_doc: SolidWorks model document
            resolved_path: Full path to save file to

        Raises:
            Exception: If both SaveAs2 and SaveAs3 fail to produce file.
        """
        logger.warning(
            "[pywin32.export_file] SaveAs2 did not produce {}, falling back to SaveAs3",
            resolved_path,
        )
        try:
            target_doc.SaveAs3(resolved_path, 0, _EXPORT_OPTIONS)
        except Exception as exc:
            logger.warning(
                "[pywin32.export_file] SaveAs3 also failed: {}",
                str(exc),
            )

        if not os.path.exists(resolved_path):
            raise Exception(
                f"STL export failed for {resolved_path} "
                "(tried Extension.SaveAs2 and SaveAs3)"
            )

    def _export_stl(
        self, target_doc: Any, ext: Any, resolved_path: str
    ) -> dict[str, Any]:
        """Write ``resolved_path`` as one STL file, a part or a whole assembly.

        SolidWorks puts an assembly in one file only while the user's STL
        option "all components in one file" (``swSTLComponentsIntoOneFile``)
        is on; with it off it writes a file per component and no
        ``resolved_path``. So for an assembly the option is turned on for the
        export and the user's value put back afterwards, as
        ``export_stl_with_settings`` does for the mesh options, and files
        SolidWorks still wrote per component are named in the error.

        Args:
            target_doc: The document to export.
            ext: Its ``IModelDocExtension``.
            resolved_path: The absolute ``.stl`` path.

        Returns:
            dict[str, Any]: ``file_path``; ``units``, the unit the file was
            written in (``swExportStlUnits``; ``None`` when unreadable);
            ``document_type`` (``part``, ``assembly`` or ``None``); and for an
            assembly ``mesh`` (``applied``, and whether the user's option was
            ``restored``).

        Raises:
            RuntimeError: When SolidWorks wrote files per component instead.
        """
        app = self.swApp
        doc_type = self._attempt(lambda: self._get_attr_or_call(target_doc, "GetType"))
        applied = stl_settings.Applied()
        if doc_type == 2 and app is not None:
            # A refused option is put back by apply_changes; the export goes
            # on, and split files are named below.
            applied = (
                self._attempt(
                    lambda: stl_settings.apply_changes(app, [stl_settings.ONE_FILE])
                )
                or applied
            )
        units = stl_settings.unit_name(
            self._attempt(
                lambda: app.GetUserPreferenceIntegerValue(stl_settings.STL_UNITS)  # type: ignore[union-attr]
            )
        )
        before = stl_settings.component_files(resolved_path)
        try:
            # No export data for an assembly: SaveAs2 never took it (every
            # call failed on its arguments, and SaveAs3 wrote the file), so
            # what its Merge would do to the components is unchecked.
            stl_data = None if doc_type == 2 else self._prepare_stl_export_data()
            if not self._save_stl_with_extension(ext, stl_data, resolved_path):
                stl_settings.refuse_split_export(resolved_path, before)
                try:
                    self._save_stl_with_fallback(target_doc, resolved_path)
                except Exception:
                    stl_settings.refuse_split_export(resolved_path, before)
                    raise
        finally:
            not_restored = (
                stl_settings.restore(app, applied.previous) if applied.previous else []
            )
        data: dict[str, Any] = {
            "file_path": resolved_path,
            "units": units,
            "document_type": (
                _STL_DOCUMENT_TYPES.get(doc_type) if isinstance(doc_type, int) else None
            ),
        }
        if applied.previous:
            data["mesh"] = {"applied": applied.labels, "restored": not not_restored}
        return data

    async def export_file(self, file_path: str, format_type: str) -> AdapterResult[Any]:
        """Export the current model to a file.

        The selection is cleared first, whatever the format: SolidWorks
        exports only the selected entities when something is selected.

        Args:
            file_path (str): Path to the target file.
            format_type (str): The format type value.

        Returns:
            AdapterResult[Any]: For STL, ``data`` is what :meth:`_export_stl`
            returns (``file_path``, ``units``, ``document_type``, and
            ``mesh`` for an assembly); ``None`` for the other formats.

        Raises:
            Exception: If the operation cannot be completed.
            RuntimeError: No active SolidWorks document for export.
        """
        if not self.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )

        def _export_operation() -> dict[str, Any] | None:
            """Build internal export operation.

            Returns:
                dict[str, Any] | None: The STL export's details; ``None``
                for the other formats.

            Raises:
                Exception: If the operation cannot be completed.
                RuntimeError: No active SolidWorks document for export.
            """
            format_map = {
                "step": 0,  # swSaveAsSTEP
                "iges": 1,  # swSaveAsIGS
                "stl": 2,  # swSaveAsSTL
                "pdf": 3,  # swSaveAsPDF
                "dwg": 4,  # swSaveAsDWG
                "jpg": 5,  # swSaveAsJPEG
                "glb": 41,  # swSaveAsGLTF (binary GLTF, SW 2023+)
                "gltf": 41,  # same enum value, text GLTF
            }

            format_lower = format_type.lower()
            if format_lower not in format_map:
                raise Exception(f"Unsupported export format: {format_type}")

            resolved_path = os.path.abspath(file_path)
            os.makedirs(os.path.dirname(resolved_path), exist_ok=True)

            if os.path.exists(resolved_path):
                self._attempt(lambda: os.remove(resolved_path))

            # Prefer swApp.ActiveDoc — more reliably typed than the late-bound
            # IDispatch reference stored in self.currentModel after OpenDoc6.
            # Use getattr so tests can pass a SimpleNamespace without ActiveDoc.
            target_doc = (
                getattr(self.swApp, "ActiveDoc", None) if self.swApp else None
            ) or self.currentModel

            # With something selected SolidWorks exports only the selection,
            # and says nothing: an STL after add_chamfer held the chamfer
            # band alone (592 triangles, y 1.0-1.4 mm) instead of the lid
            # (18,738 triangles). Every format goes out whole.
            clear_selection(self, target_doc)

            # ----------------------------------------------------------------
            # STL export: Extension.SaveAs2 for parts AND assemblies, SaveAs3
            # when it writes nothing (_export_stl).
            # ----------------------------------------------------------------
            if format_lower == "stl":
                # For assemblies, resolve lightweight components first so all
                # geometry is available for the mesh export.
                self._attempt(lambda: target_doc.ResolveAllLightweightComponents(True))  # type: ignore[union-attr]

                ext = getattr(target_doc, "Extension", None)
                if ext is None:
                    raise RuntimeError("No Extension object available for STL export")

                return self._export_stl(target_doc, ext, resolved_path)

            # ----------------------------------------------------------------
            # All other formats — classic SaveAs3 path.
            # SaveAs3 signature: SaveAs3(FileName, Version, Options)
            # Version = 0 means "current version" (swSaveAsCurrentVersion).
            # SolidWorks infers the export format from the file extension, so
            # we must NOT pass the format-enum value as the Version argument.
            # ----------------------------------------------------------------
            _ = format_map[format_lower]  # validate format is known; value unused
            logger.debug(
                "[pywin32.export_file] SaveAs3 {} (version=0, options=Silent)",
                resolved_path,
            )
            success = target_doc.SaveAs3(  # type: ignore[union-attr]
                resolved_path,
                0,  # swSaveAsCurrentVersion — format inferred from file extension
                _EXPORT_OPTIONS,
            )

            if not success and not os.path.exists(resolved_path):
                raise Exception(
                    f"SaveAs3 returned False and no file produced: {resolved_path}"
                )

            return None

        return self._handle_com_operation("export_file", _export_operation)

    async def export_stl_with_settings(
        self, file_path: str, settings: dict[str, Any]
    ) -> AdapterResult[dict[str, Any]]:
        """Export the active document to STL with these mesh settings for this file.

        SolidWorks keeps the STL options as the user's preferences; they are
        changed for the export and put back afterwards.

        Args:
            file_path (str): Path to the ``.stl`` file.
            settings (dict[str, Any]): Any of ``resolution``, ``deviation_mm``,
                ``angle_deg``, ``units`` and ``binary``.

        Returns:
            AdapterResult[dict[str, Any]]: ``file_path``, ``mesh`` (the
            settings ``applied``, and whether the user's were ``restored``),
            and the export's ``units`` and ``document_type``.
        """
        try:
            changes = stl_settings.preference_changes(settings)
        except ValueError as exc:
            return AdapterResult(status=AdapterResultStatus.ERROR, error=str(exc))
        app = self.swApp
        if app is None or not self.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )
        applied = self._handle_com_operation(
            "set_stl_options", lambda: stl_settings.apply_changes(app, changes)
        )
        if not applied.is_success or applied.data is None:
            return cast(AdapterResult[dict[str, Any]], applied)
        previous, labels = applied.data.previous, applied.data.labels
        try:
            exported = await self.export_file(file_path, "stl")
        finally:
            restored = self._handle_com_operation(
                "restore_stl_options", lambda: stl_settings.restore(app, previous)
            )
        not_restored = (
            restored.data
            if restored.is_success
            else [pref for _kind, pref, _old in previous]
        )
        if not exported.is_success:
            return cast(AdapterResult[dict[str, Any]], exported)
        # The export's own option (an assembly's one file) joins the settings.
        data = dict(exported.data) if isinstance(exported.data, dict) else {}
        own = data.pop("mesh", {"applied": [], "restored": True})
        data["file_path"] = os.path.abspath(file_path)
        data["mesh"] = {
            "applied": labels + own["applied"],
            "restored": not not_restored and own["restored"],
        }
        return AdapterResult(
            status=AdapterResultStatus.SUCCESS,
            data=data,
            execution_time=exported.execution_time,
        )

    def _get_document_type(self) -> str:
        """Helper method to get document type.

        Returns:
            str: The resulting text value.
        """
        if not self.currentModel:
            return "Unknown"

        doc_type = self._get_attr_or_call(self.currentModel, "GetType")
        type_map = {1: "Part", 2: "Assembly", 3: "Drawing"}
        return type_map.get(doc_type, "Unknown")

    def _invoke_run_macro2(
        self, macro_path: str, module_name: str, proc_name: str
    ) -> dict[str, Any]:
        """Call swApp.RunMacro2 and parse the result into a result dict.

        Args:
            macro_path: Absolute path to the VBA macro file.
            module_name: VB module name (parsed from the file or stem fallback).
            proc_name: Entry-point procedure name, typically "main".

        Returns:
            dict[str, Any]: {"macro_path", "module_name", "errors"} on success.

        Raises:
            SolidWorksMCPError: If RunMacro2 reports failure.
        """
        # nRetval (5th arg) is ByRef Long. Passing a plain 0 raises
        # DISP_E_TYPEMISMATCH ('Type mismatch.', arg index 5) under pywin32
        # late binding - it must be a VT_BYREF|VT_I4 VARIANT (issue #91).
        logger.debug(
            "RunMacro2: path={!r} module={!r} proc={!r}",
            macro_path,
            module_name,
            proc_name,
        )
        retval = _byref_long(0)
        result = self.swApp.RunMacro2(  # type: ignore[union-attr]
            macro_path, module_name, proc_name, 0, retval
        )
        if isinstance(result, (list, tuple)):
            success, errors = result[0], result[1]
        else:
            success, errors = bool(result), getattr(retval, "value", 0)
        logger.debug(
            "RunMacro2 returned success={} error={}",
            bool(success),
            _run_macro_error_name(errors),
        )
        if not success:
            hint = ""
            if _run_macro_error_name(errors).endswith("(Invalidindex)"):
                hint = (
                    " - RunMacro2 could not resolve the module/procedure; "
                    f"check that module {module_name!r} and procedure "
                    f"{proc_name!r} exist in the .swp"
                )
            raise SolidWorksMCPError(
                f"RunMacro2 failed for {macro_path}, module={module_name!r}, "
                f"proc={proc_name!r}, errors={_run_macro_error_name(errors)}{hint}"
            )
        return {
            "macro_path": macro_path,
            "module_name": module_name,
            "proc_name": proc_name,
            "errors": errors,
        }

    async def execute_macro(
        self, params: dict[str, Any]
    ) -> AdapterResult[dict[str, Any]]:
        """Provide execute macro support for the py win32 adapter.

        Args:
            params (dict[str, Any]): The params value.

        Returns:
            AdapterResult[dict[str, Any]]: The result produced by the operation.

        Raises:
            SolidWorksMCPError: If the operation cannot be completed.
        """
        macro_path = params.get("macro_path") or params.get("macro_file") or ""
        if not macro_path:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No macro_path provided"
            )
        if not os.path.isfile(macro_path):
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=f"Macro file not found: {macro_path}",
            )

        def _run() -> dict[str, Any]:
            """Resolve module/proc names and delegate to _invoke_run_macro2.

            Returns:
                dict[str, Any]: A dictionary containing the resulting values.

            Raises:
                SolidWorksMCPError: If the operation cannot be completed.
            """
            module_name = _parse_vb_module_name(macro_path)
            proc_name = params.get("proc_name", "main")
            return self._invoke_run_macro2(macro_path, module_name, proc_name)

        return self._handle_com_operation("execute_macro", _run)

    async def run_api_snippet(
        self, code: str, timeout_s: float = 60.0, compile_only: bool = False
    ) -> AdapterResult[dict[str, Any]]:
        """Run a C# snippet on the running SolidWorks, in its own process.

        The snippet's process attaches to SolidWorks itself
        (``solidworks.api_snippets``), so no COM call is made here and the
        connect-thread rule holds. A run still goes through
        ``_handle_com_operation`` (a compile-only one doesn't touch
        SolidWorks and skips it) for the busy check, the dialog watchdog, the
        minimized window and the settle pause, and so the document it leaves
        active is remembered. The client going away, or the operation limit,
        stops it (``limits.check`` while it runs).

        Args:
            code (str): The snippet.
            timeout_s (float): Seconds before its process tree is killed.
            compile_only (bool): Compile and find ``Run`` only.

        Returns:
            AdapterResult[dict[str, Any]]: The outcome; on failure, ``data``
            holds the compile errors or exception, stdout and stderr.
        """
        from .solidworks import api_snippets

        try:
            runner = api_snippets.SnippetRunner.for_install(
                self.config_dict.get("solidworks_year")
            )
        except api_snippets.SnippetSetupError as exc:
            return api_snippets.setup_failure(exc)

        def _run() -> dict[str, Any]:
            """Run the snippet, stopping when the client goes or time runs out."""
            return runner.run(
                code,
                timeout_s,
                compile_only,
                should_stop=lambda: limits.check("running the API snippet"),
                # Bound by SOLIDWORKS_MCP_SOLIDWORKS_PID: that SolidWorks, not
                # the one GetActiveObject finds (0 when unset, as before).
                solidworks_pid=self._chosen_pid,
            )

        if compile_only:
            started = time.time()
            try:
                outcome = _run()
            except limits.OperationStopped as exc:
                return AdapterResult(status=AdapterResultStatus.ERROR, error=str(exc))
            return api_snippets.snippet_result(outcome, time.time() - started)
        ran = self._handle_com_operation("run_api_snippet", _run)
        if ran.is_error or not isinstance(ran.data, dict):
            return ran
        return api_snippets.snippet_result(ran.data, ran.execution_time)
