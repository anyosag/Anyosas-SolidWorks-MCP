"""Classify tool failures into actionable error categories.

The MCP tool error boundary (``tool_boundary``) asks this module what kind of
failure it is looking at, so the payload can carry an ``error_type`` and a
``hint`` telling the caller what to do next instead of an opaque message.

Adapter errors usually arrive as *strings* - ``_handle_com_operation`` flattens
COM exceptions to ``"COM error in <op>: (<hresult>, '<text>', ...)"`` - so every
rule can match on the message text, and COM rules also on the HRESULT taken
from either a ``com_error`` exception or that text.

Rules are evaluated in order; the first match wins. Add a category by
appending a rule - callers never change.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# HRESULTs (signed 32-bit, as pywin32 reports them).
RPC_E_DISCONNECTED = -2147417848  # 0x80010108
RPC_S_SERVER_UNAVAILABLE = -2147023174  # 0x800706BA
RPC_S_CALL_FAILED = -2147023170  # 0x800706BE
DISP_E_MEMBERNOTFOUND = -2147352573  # 0x80020003
DISP_E_TYPEMISMATCH = -2147352571  # 0x80020005

_HRESULT_IN_TEXT = re.compile(r"\((-\d{9,10}),")

OPERATION_FAILED = "operation_failed"
INTERNAL = "internal"
INVALID_INPUT = "invalid_input"
NOT_SUPPORTED = "not_supported"
NOT_SUPPORTED_HINT = (
    "The active adapter cannot perform this operation. Use the real SolidWorks "
    "adapter, another tool, or do this step in SolidWorks directly."
)


@dataclass(frozen=True)
class Classification:
    """The category of a failure and the next step to suggest."""

    error_type: str
    hint: str


@dataclass(frozen=True)
class ErrorRule:
    """Matches a failure by HRESULT and/or a case-insensitive message pattern."""

    error_type: str
    hint: str
    hresults: frozenset[int] = field(default_factory=frozenset)
    patterns: tuple[str, ...] = ()

    def matches(self, message: str, hresult: int | None) -> bool:
        """Return True when the HRESULT or any pattern matches."""
        if hresult is not None and hresult in self.hresults:
            return True
        return any(re.search(p, message, re.IGNORECASE) for p in self.patterns)


SOLIDWORKS_DIALOG = "solidworks_dialog"
CONFIRMATION_REQUIRED = "confirmation_required"
SOLIDWORKS_RECONNECTED = "solidworks_reconnected"
ACTIVE_DOCUMENT_CHANGED = "active_document_changed"
SOLIDWORKS_BUSY = "solidworks_busy"
OPERATION_STOPPED = "operation_stopped"
API_SNIPPET_FAILED = "api_snippet_failed"
EXPORT_INVALID = "export_invalid"
EDGE_SCAN_TOO_LARGE = "edge_scan_too_large"
EXPECTATION_FAILED = "expectation_failed"
HOST_UNREACHABLE = "host_unreachable"
SOLIDWORKS_LOW_MEMORY = "solidworks_low_memory"

DEFAULT_RULES: tuple[ErrorRule, ...] = (
    # Before the dialog rule: this one dialog's text is what decides. The
    # server refuses calls while SolidWorks shows its low-memory box, and a
    # call that opened one quotes it.
    ErrorRule(
        error_type=SOLIDWORKS_LOW_MEMORY,
        hint=(
            "SolidWorks is low on memory and shows a box asking whether to "
            "continue (`data.dialog`). The server can't cancel it, and every "
            "command sent while it is open adds another, so it sends none. Ask "
            "the user to answer it in SolidWorks (No is what SolidWorks "
            "recommends) and to free memory: close documents or other "
            "programs, or restart SolidWorks. Then retry: a call refused while "
            "the box was open ran nothing; one that opened it may have stopped "
            "partway."
        ),
        patterns=(r"\blow on (committed |virtual |available )?memory\b",),
    ),
    # First: a dialog's own text can contain anything ("file not found",
    # "not connected"), and must not be classified by it.
    ErrorRule(
        error_type=SOLIDWORKS_DIALOG,
        hint=(
            "SolidWorks opened a dialog during this operation; its title, text "
            "and buttons are in `data.dialog`. The server cancelled it (it never "
            "answers Save or Don't Save), so the operation may not have "
            "finished. If the dialog asks for a decision, tell the user what it "
            "says; otherwise fix its cause and retry. When it could not be "
            "cancelled, SolidWorks was brought to the front for the user to "
            "answer it."
        ),
        patterns=(r"solidworks showed a dialog during",),
    ),
    ErrorRule(
        error_type=CONFIRMATION_REQUIRED,
        hint=(
            "Nothing was saved. Saving would overwrite the user's existing files "
            "listed in `data.files` with their unsaved changes. Ask the user "
            "whether to save those changes; if they agree, call the same tool "
            "again with `overwrite_modified_references: true`."
        ),
        patterns=(r"would overwrite \d+ modified file",),
    ),
    # Early: the message quotes the feature tool's own message, which can
    # name anything a later rule matches.
    ErrorRule(
        error_type=EXPECTATION_FAILED,
        hint=(
            "The feature was made and is in the model, but the part doesn't "
            "measure what `expect` said; `data.verification.checks` has each "
            "value expected and measured. Don't call the tool again, which adds "
            "a second feature: change the feature (edit_feature) or remove it "
            "(undo, or delete_feature), and check again with verify_model. If "
            "the expectation was wrong, carry on."
        ),
        patterns=(r"but the part does not meet `expect`",),
    ),
    # Early: the message quotes paths, which can hold any word.
    ErrorRule(
        error_type=HOST_UNREACHABLE,
        hint=(
            "Nothing was opened or read: a file it needs is on a network host "
            "that didn't answer (`data.reference_check` lists them when it was "
            "an open). SolidWorks waits on each such file, about 220 s. For "
            "open_model, call again with missing_references 'skip' to open it "
            "without them (an assembly loads only the components that are "
            "there), or 'search' to wait. Check the network or VPN if the "
            "share should be there."
        ),
        patterns=(r"didn't answer within \d",),
    ),
    # Before the COM rules: a snippet's own exception text can name any
    # COM error, and the snippet, not the server, is what to fix.
    ErrorRule(
        error_type=API_SNIPPET_FAILED,
        hint=(
            "The C# snippet failed; what it did in SolidWorks before failing "
            "stays. `data` says where: compile_errors (line numbers count from "
            "the snippet's first line; the compiler is C# 5), exception (type, "
            "message, HRESULT and the snippet line), stdout and stderr. Fix the "
            "snippet and check it with compile_only true. For an argument rule "
            "(selection marks, nulls) read the member's Remarks with "
            "get_api_remarks; for an enum value use lookup_api_enum. A timeout "
            "kills the snippet's process, but a SolidWorks call already running "
            "finishes."
        ),
        patterns=(r"api snippet failed \(",),
    ),
    # Before solidworks_unavailable: the message says the old SolidWorks
    # has exited, which that rule also matches.
    ErrorRule(
        error_type=SOLIDWORKS_RECONNECTED,
        hint=(
            "SolidWorks was restarted (or crashed and was started again), and "
            "the server has reconnected to it; this call did nothing. "
            "Documents and sketches from before are gone unless the user "
            "reopened them. The next call works on the active document the "
            "message names; check with list_open_documents, reopen or recreate "
            "what you need (open_model, create_part, or `document` to pick "
            "another), then retry."
        ),
        patterns=(r"has reconnected to the solidworks running now",),
    ),
    ErrorRule(
        error_type="solidworks_unavailable",
        hint=(
            "SolidWorks is not reachable - it was closed or crashed, or the "
            "one SOLIDWORKS_MCP_SOLIDWORKS_PID names isn't running. Tell the "
            "user what the message says. Usually they start SolidWorks and the "
            "next call reconnects to it (restart the MCP server only if it "
            "still fails); a server bound to one SolidWorks process needs the "
            "restart the message describes. Documents open before are gone "
            "unless the user reopens them."
        ),
        hresults=frozenset(
            {RPC_E_DISCONNECTED, RPC_S_SERVER_UNAVAILABLE, RPC_S_CALL_FAILED}
        ),
        patterns=(
            r"rpc server is unavailable",
            r"object invoked has disconnected",
            r"not connected to solidworks",
            r"solidworks (application )?(is )?not connected",
            r"solidworks is not running",
            r"the solidworks this server was connected to has exited",
        ),
    ),
    ErrorRule(
        error_type=ACTIVE_DOCUMENT_CHANGED,
        hint=(
            "Nothing was done: since this session's last call, the user or "
            "another program switched SolidWorks to another document, and the "
            "call would have changed that one. If the user didn't say which "
            "document to work on, ask. Then retry with `document` set to it "
            "(the message names both), or call activate_document first."
        ),
        patterns=(r"active document changed between calls",),
    ),
    ErrorRule(
        error_type=SOLIDWORKS_BUSY,
        hint=(
            "Nothing was run: SolidWorks is still busy with a long operation (an "
            "earlier call, another program, or the user) and isn't answering. "
            "Wait a minute and retry. If it stays busy, tell the user; if no "
            "one is using it, it may be stuck and need restarting."
        ),
        patterns=(r"solidworks is busy: it has not answered",),
    ),
    ErrorRule(
        error_type=OPERATION_STOPPED,
        hint=(
            "The server stopped this operation part-way: it ran past "
            "SOLIDWORKS_MCP_OPERATION_TIMEOUT_SECONDS, or the client went away. "
            "Check what it did (list_features, get_model_info), then do the work "
            "in smaller pieces, e.g. fewer edges or outlines per call."
        ),
        patterns=(
            r"ran past its \d+ s limit",
            r"the mcp client disconnected",
        ),
    ),
    ErrorRule(
        error_type="com_wrong_thread",
        hint=(
            "A SolidWorks call ran off the thread that connected - a server "
            "bug. Report the tool name; restart the MCP server to recover."
        ),
        patterns=(r"belong to the thread that called connect",),
    ),
    ErrorRule(
        error_type="circuit_open",
        hint=(
            "Calls to this operation are paused after repeated failures. Fix "
            "the underlying error, then call `reset_circuit_breaker` (or wait "
            "for the breaker timeout, SOLIDWORKS_MCP_CIRCUIT_BREAKER_TIMEOUT "
            "seconds) and retry."
        ),
        patterns=(r"circuit breaker is (open|half[_-]open)",),
    ),
    ErrorRule(
        error_type="com_member_not_found",
        hint=(
            "SolidWorks could not resolve this API member. Usually a server "
            "bug: a method called without being flagged as one (report the "
            "tool name). After a SolidWorks upgrade it can be a stale type "
            "cache: delete %TEMP%\\gen_py and restart the MCP server."
        ),
        hresults=frozenset({DISP_E_MEMBERNOTFOUND}),
        patterns=(r"member not found",),
    ),
    ErrorRule(
        error_type="com_type_mismatch",
        hint=(
            "SolidWorks rejected an argument's COM type. This is a server bug; "
            "report the tool name and arguments."
        ),
        hresults=frozenset({DISP_E_TYPEMISMATCH}),
        patterns=(r"type mismatch",),
    ),
    ErrorRule(
        error_type=NOT_SUPPORTED,
        hint=NOT_SUPPORTED_HINT,
        patterns=(
            r"does not support",
            r"no adapter capability",
            r"only available on windows",
            r"not available",
        ),
    ),
    ErrorRule(
        error_type="wrong_document_type",
        hint=(
            "The active document is the wrong kind for this tool. Create or "
            "activate the right one (create_part, create_assembly, "
            "create_drawing or activate_document), then retry."
        ),
        patterns=(
            r"(requires|needs) an? (active )?(part|assembly|drawing)"
            r"( or (part|assembly|drawing))? document",
        ),
    ),
    ErrorRule(
        error_type="no_active_sketch",
        hint="Create or open a sketch first (create_sketch), then retry.",
        patterns=(r"no active sketch",),
    ),
    ErrorRule(
        error_type="no_active_document",
        hint=(
            "Open or create a document first (open_model / create_part), or "
            "activate one with activate_document, then retry."
        ),
        patterns=(r"no active (model|document)",),
    ),
    # Before feature_not_built: a cut that built nothing names it too.
    ErrorRule(
        error_type="sketch_contours_intersect",
        hint=(
            "Nothing was built: closed contours in the sketch cross or touch, so "
            "SolidWorks can't tell its regions apart. The message names them. "
            "Give regions: 'all' to build every region they enclose as one solid "
            "(a contour inside another is filled too), or move or resize them so "
            "the regions are apart, or draw one outline that is their union "
            "(add_outlines with arcs), then extrude or cut again."
        ),
        patterns=(r"\bsketch contours intersect\b",),
    ),
    ErrorRule(
        error_type="feature_not_built",
        hint=(
            "SolidWorks accepted the call but the geometry gave it nothing to "
            "build. For a cut: the profile must be a closed loop that overlaps "
            "the solid within the depth; one-direction cuts already try both "
            "directions, so change the sketch, its plane, the depth or use "
            "end_condition 'ThroughAll' rather than retrying as is."
        ),
        patterns=(r"built no feature",),
    ),
    # A boss SolidWorks returned nothing for (``FeatureExtrusion`` null, in
    # ``adapters/solidworks/features.py``). Crossing contours are matched
    # above: ``_union_or_explained`` adds them to this message. The TubeRack
    # build (2026-11-23): apart, closed loops ending on a wall plane whose
    # opening edges sat 0.003 to 0.03 mm off it failed every time, and built
    # once run 0.3 mm into the solid.
    ErrorRule(
        error_type="feature_not_built",
        hint=(
            "SolidWorks made no boss from the sketch. Contours that cross or "
            "touch are named in this message when the server could read the "
            "sketch. With none named, the usual cause is the body the boss "
            "meets: a loop that ends on an existing face, or runs along its "
            "edges, almost but not exactly (a few hundredths of a mm off, e.g. "
            "coordinates rounded to 0.01 mm against edges made at more "
            "decimals) leaves near-coincident faces that SolidWorks can't "
            "merge. Run the boss about 0.3 mm past that face into the solid, or "
            "keep the loop clear of it, and reuse the exact coordinates of the "
            "features it meets. A draft angle that closes the profile before "
            "the depth fails the same way. Change the sketch or the depth, then "
            "extrude again."
        ),
        patterns=(r"\bfailed to create extrusion feature\b",),
    ),
    # A chamfer SolidWorks returned nothing for (``InsertFeatureChamfer``
    # null, in ``adapters/solidworks/features.py``). The TubeRack build
    # (2026-11-24): a face given as 'face:x,y,z' whose boundary mixed concave
    # inside-corner edges with convex end edges failed every time, while a
    # face of convex edges alone (its tangent edges skipped) and one of
    # concave edges alone (material added) both built.
    ErrorRule(
        error_type="feature_not_built",
        hint=(
            "SolidWorks made no chamfer from the edges or face it was given. "
            "When a face was given ('face:x,y,z'), the usual cause is a boundary "
            "that mixes convex edges (outside corners, which a chamfer cuts) "
            "with concave ones (inside corners, which it fills): one chamfer "
            "often can't take both. Select one kind with select_edges "
            "(face_point [x, y, z] mm on that face, convexity 'convex' or "
            "'concave'), call add_chamfer with no edge_names, and chamfer the "
            "other kind in a second call if it needs one. A distance longer "
            "than a face beside the edge fails the same way: try a smaller one."
        ),
        patterns=(r"\bfailed to create chamfer\b",),
    ),
    # A pattern SolidWorks made nothing of, with a Thread feature listed
    # (``pattern_seeds.SeedPlan.refusal``). Before the pattern rule below: with
    # both named, the thread is the likelier cause, the seeds being left out.
    ErrorRule(
        error_type=OPERATION_FAILED,
        hint=(
            "SolidWorks made no pattern of a Thread feature. Pattern the rod or "
            "hole without its thread, then cut each thread with its own "
            "create_thread call; they come out in the same phase."
        ),
        patterns=(r"which SolidWorks made no pattern of",),
    ),
    # A pattern or mirror SolidWorks made nothing of, with a pattern or mirror
    # among the features listed (``pattern_seeds.SeedPlan.refusal``).
    ErrorRule(
        error_type=OPERATION_FAILED,
        hint=(
            "SolidWorks made nothing, and a feature listed is a pattern or "
            "mirror. A pattern carries its own seeds, and SolidWorks refuses one "
            "listed with features it is built from; those the server could read "
            "were already left out. List the pattern without the others it "
            "repeats, or pattern them in a call of their own."
        ),
        patterns=(r"refuses one listed with features it already repeats",),
    ),
    # Before not_found: the message quotes edge_rules' "No matching edges
    # found", which not_found also matches.
    ErrorRule(
        error_type=INVALID_INPUT,
        hint=(
            "Nothing was changed: the fillet or chamfer was given no edges. "
            "Select its new edges first (select_edges or select_face_edges) "
            "and call again with edges: 'selection', or change edge_rules; "
            "the message says how many edges each rule kept."
        ),
        patterns=(r"\bno new edges for\b",),
    ),
    ErrorRule(
        error_type="not_found",
        hint=(
            "Check the name or path - list what exists first (list_features, "
            "list_open_documents, list_drawing_views) and use an exact name."
        ),
        patterns=(
            r"\bnot found\b",
            r"does not exist",
            r"\bno such\b",
            r"\bno [\w.-]+( \w+)? found\b",
            r"\bhas no (\w+ )?(edges|faces)\b",
            r"\bhas no [\w-]+ body\b",
            r"\bno view named\b",
            r"\bno open document matches\b",
        ),
    ),
    # An adapter that finds the arguments can't be used as given (two names
    # for one component, a suppressed one) says "Invalid request: ...".
    ErrorRule(
        error_type=INVALID_INPUT,
        hint=(
            "Nothing was changed: an argument can't be used as given. The "
            "message names it and why; fix it (or the model, e.g. unsuppress "
            "a component) and call again."
        ),
        patterns=(r"\binvalid request:",),
    ),
    # An export SolidWorks reported done whose file, read back, is missing,
    # empty or not its format (``utils/export_check``).
    ErrorRule(
        error_type=EXPORT_INVALID,
        hint=(
            "SolidWorks said the export worked, but the file it left is missing, "
            "empty or not in the format; `data.file_check` says what was read. "
            "Check that the file's extension is the format's, that the folder "
            "can be written, and that the active document can be exported that "
            "way (DWG and PDF of a drawing); then export again."
        ),
        patterns=(r"\bis not a valid [\w.-]+ file\b",),
    ),
    # select_edges with no source on a big part (``edge_rules.ScanTooLarge``):
    # nothing was described or selected, by design.
    ErrorRule(
        error_type=EDGE_SCAN_TOO_LARGE,
        hint=(
            "Nothing was selected: with no source, select_edges would describe "
            "every edge it reaches, about 0.1 s each; `data` has the count and "
            "the estimate. Scope the query: take the edges from a `feature` (the "
            "faces it made) or a face (`face_point`, `side`, `plane`), or give a "
            "tighter `inside_box` around the edges you want. If the whole part "
            "is what you need, call again with `scan_whole_part: true`."
        ),
        patterns=(r"\bover the edge scan limit\b",),
    ),
)

_FALLBACK_HINTS = {
    OPERATION_FAILED: (
        "The SolidWorks operation failed. Read the message for the cause, "
        "adjust the inputs, and retry."
    ),
    INTERNAL: (
        "Unexpected server error - this is a bug, not a modelling problem. "
        "Report the tool name, arguments and this message."
    ),
}


#: Outcomes that say nothing about SolidWorks or the operation failing, so the
#: circuit breaker (``adapters/circuit_breaker.py``) counts them as a round
#: trip that worked: SolidWorks answered with a dialog the server cancelled;
#: nothing ran by design (a confirmation, a switched document, a busy or
#: restarted or closed SolidWorks); or the caller asked for something that
#: isn't there or can't be done. Counting them locked tools out when they
#: worked: two Save Bodies calls whose files were written but whose dialog was
#: cancelled, and the wrong-document errors that followed, opened
#: ``save_body_as_part``'s breaker on the next good call (The Dipper,
#: SOLIDWORKS 2026 SP4.1). A new category counts unless it is added here.
NOT_BREAKER_FAILURES = frozenset(
    {
        SOLIDWORKS_DIALOG,
        CONFIRMATION_REQUIRED,
        SOLIDWORKS_RECONNECTED,
        "solidworks_unavailable",
        ACTIVE_DOCUMENT_CHANGED,
        SOLIDWORKS_BUSY,
        "circuit_open",
        NOT_SUPPORTED,
        "wrong_document_type",
        "no_active_sketch",
        "no_active_document",
        INVALID_INPUT,
        "not_found",
        EDGE_SCAN_TOO_LARGE,
        EXPECTATION_FAILED,
        HOST_UNREACHABLE,
        SOLIDWORKS_LOW_MEMORY,
    }
)


def counts_toward_breaker(message: str) -> bool:
    """Whether a failed operation with this error should trip its circuit breaker.

    Args:
        message: The adapter's error text.

    Returns:
        bool: False for the outcomes in :data:`NOT_BREAKER_FAILURES`.
    """
    error_type = ErrorClassifier().classify(message).error_type
    return error_type not in NOT_BREAKER_FAILURES


def extract_hresult(message: str, exc: BaseException | None = None) -> int | None:
    """Return the COM HRESULT from a ``com_error`` or from flattened text."""
    if exc is not None:
        args = getattr(exc, "args", ())
        if args and isinstance(args[0], int):
            return args[0]
    match = _HRESULT_IN_TEXT.search(message)
    return int(match.group(1)) if match else None


class ErrorClassifier:
    """Map a failure to a :class:`Classification` using ordered rules."""

    def __init__(self, rules: tuple[ErrorRule, ...] = DEFAULT_RULES) -> None:
        self._rules = rules

    def classify(
        self,
        message: str,
        exc: BaseException | None = None,
        *,
        fallback: str = OPERATION_FAILED,
    ) -> Classification:
        """Classify ``message`` (and ``exc`` when there is one).

        Args:
            message: The error text the caller will see.
            exc: The exception, when the failure was raised rather than returned.
            fallback: Category for an unrecognised failure: ``operation_failed``
                for adapter errors, ``internal`` for unexpected exceptions.

        Returns:
            Classification: The first matching rule, else the fallback.
        """
        hresult = extract_hresult(message, exc)
        for rule in self._rules:
            if rule.matches(message, hresult):
                return Classification(rule.error_type, rule.hint)
        return Classification(fallback, _FALLBACK_HINTS[fallback])
