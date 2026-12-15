"""Two compact public tools (`query` and `act`) over CodePier v2.1 Workspace facades.

Every unified call translates strictly into one existing v2.1 tool invocation:
- `action`/`view` alone select the target tool and operation (`args.operation` and
  `args.options` overrides are rejected).
- `query` is strictly read-only (no command/test execution, file writes, session
  control, SSH capability probes, or cancellation).
- Workspace/Profile permissions, Runner-owned OpenSSH targets, and explicit
  `shell`/`git`/`test` execution categories + mandatory RCH hooks remain 100%
  enforced by the existing runtime.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from pydantic import Field, ValidationError

from shared.coding_contracts import CodingArgs
from shared.integration_contracts import NativeFile
from shared.util import DevError

UNIFIED_TOOLS = frozenset({"query", "act"})
MAX_WAIT_SECONDS = 60
CONTROL_FIELDS = frozenset({"action", "view", "args", "wait"})
NO_WAIT_ACTIONS = frozenset({"job", "cancel", "help", "whoami", "vps", "sources", "conversations", "mcp"})

# Actions where `args.action` is a legitimate target-contract field rather than
# an attempt to override the unified route.
ALLOWED_ARGS_ACTION: dict[tuple[str, str], frozenset[str] | None] = {
    ("act", "exec"): None,  # Exec.action: 'shell' | 'git' | 'test'
    ("act", "rch_job"): None,  # RCHJobControl.action: 'observe' | 'recover' | 'cancel'
    ("act", "lsp"): None,  # LSPQuery.action: 'definition' | 'references' | 'hover' | 'symbols'
    ("act", "gui"): frozenset({"action", "app_action"}),
    ("query", "execution_options"): None,  # get_execution_options.action: 'shell' | 'git' | 'test'
    ("query", "help"): None,  # help filter: args.action
}

UNIFIED_ACTIONS: dict[str, dict[str, dict[str, tuple[str, str | None]]]] = {
    "query": {
        "project": {
            "list": ("project_query", "list"),
            "open": ("project_query", "open"),
            "tests": ("project_query", "tests"),
            "routes": ("project_query", "routes"),
            "status": ("project_query", "status"),
            "readiness": ("project_query", "readiness"),
            "dashboard": ("project_query", "dashboard"),
            "resolve": ("workspace", "resolve"),
            "context": ("workspace", "context"),
            "lsp_status": ("workspace", "lsp_status"),
        },
        "file": {
            "file": ("read", "file"),
            "batch": ("read", "batch"),
        },
        "tree": {
            "tree": ("project_query", "tree"),
        },
        "knowledge": {
            "query": ("project_knowledge_query", None),
        },
        "changes": {
            "changes": ("read", "changes"),
        },
        "history": {
            "history": ("read", "history"),
        },
        "symbols": {
            "symbols": ("read", "symbols"),
        },
        "artifacts": {
            "list": ("read", "artifacts"),
            "get": ("read", "artifact"),
        },
        "search": {
            "start": ("process", "search_start"),
            "get": ("process", "search_get"),
        },
        "job": {
            "list": ("task_query", "list"),
            "get": ("task_query", "get"),
            "wait": ("task_query", "wait"),
            "trace": ("task_query", "trace"),
            "diagnostics": ("task_query", "diagnostics"),
            "activity": ("task_query", "activity"),
            "agent": ("process", "agent"),
            "validation_get": ("process", "validation_get"),
            "validation_list": ("process", "validation_list"),
        },
        "skills": {
            "list": ("project_query", "skills"),
            "read": ("project_query", "skill"),
        },
        "tasks": {
            "list": ("project_query", "tasks"),
        },
        "worktrees": {
            "list": ("workspace", "worktree_list"),
        },
        "sources": {
            "list": ("sources_list", None),
        },
        "execution_options": {
            "get": ("get_execution_options", None),
        },
        "vps": {
            "list": ("vps", None),
        },
        "conversations": {
            "list": ("conversations", "list"),
            "get": ("conversations", "get"),
        },
        "whoami": {
            "access": ("get_access_context", None),
            "profile": ("get_profile", None),
        },
        "mcp": {
            "inspect": ("mcp_discover", None),
        },
        "help": {
            "help": ("project_query", "help"),
        },
    },
    "act": {
        "exec": {
            "run": ("exec", None),
        },
        "session": {
            "open": ("session", "open"),
            "exec": ("session", "exec"),
            "read": ("session", "read"),
            "write": ("session", "write"),
            "resize": ("session", "resize"),
            "signal": ("session", "signal"),
            "status": ("session", "status"),
            "close": ("session", "close"),
        },
        "vps_tmux_probe": {
            "probe": ("vps_tmux_probe", None),
        },
        "vps_stage": {
            "stage": ("vps_artifact_stage", None),
        },
        "edit": {
            "edit": ("edit", "file"),
            "write": ("write", "file"),
        },
        "restore": {
            "restore": ("edit", "restore"),
        },
        "checkpoint": {
            "checkpoint": ("edit", "checkpoint"),
        },
        "import": {
            "import": ("write", "import"),
        },
        "artifact": {
            "register": ("write", "artifact"),
        },
        "knowledge": {
            "build": ("project_knowledge_build", None),
        },
        "baseline": {
            "open": ("workspace", "open"),
        },
        "cancel": {
            "cancel": ("process", "cancel"),
            "search": ("process", "search_cancel"),
        },
        "rch_job": {
            "control": ("process", "rch_job"),
        },
        "validate": {
            "run": ("process", "validate"),
        },
        "lsp": {
            "query": ("read", "lsp"),
        },
        "project_create": {
            "create": ("projects_create", None),
        },
        "worktree": {
            "create": ("workspace", "worktree_create"),
            "remove": ("workspace", "worktree_remove"),
        },
        "conversations": {
            "associate": ("conversations", "associate"),
        },
        "mcp": {
            "call": ("mcp_call", None),
        },
        "gui": {
            "status": ("browser", "status"),
            "open": ("browser", "open"),
            "snapshot": ("browser", "snapshot"),
            "action": ("browser", "action"),
            "close": ("browser", "close"),
            "app_status": ("computer", "status"),
            "apps": ("computer", "apps"),
            "app_open": ("computer", "open"),
            "observe": ("computer", "observe"),
            "app_action": ("computer", "action"),
            "app_close": ("computer", "close"),
        },
    },
}

# Leaf backend tool for facade operations so unsupported fields are rejected cleanly.
_LEAF_TOOLS: dict[tuple[str, str | None], str] = {
    ("project_query", "list"): "projects_list",
    ("project_query", "open"): "open_workspace",
    ("project_query", "tree"): "fs_tree",
    ("project_query", "skills"): "skills_list",
    ("project_query", "skill"): "skills_read",
    ("project_query", "tasks"): "tasks_list",
    ("project_query", "status"): "execution_info",
    ("project_query", "readiness"): "readiness_get",
    ("project_query", "dashboard"): "workspace_status",
    ("project_query", "routes"): "project_routes_get",
    ("project_query", "tests"): "project_tests_list",
    ("workspace", "open"): "open_workspace",
    ("workspace", "resolve"): "projects_resolve",
    ("workspace", "context"): "project_context",
    ("workspace", "lsp_status"): "lsp_status",
    ("workspace", "worktree_list"): "worktrees_list",
    ("workspace", "worktree_create"): "worktrees_create",
    ("workspace", "worktree_remove"): "worktrees_remove",
    ("task_query", "list"): "operations_list",
    ("task_query", "get"): "operations_get",
    ("task_query", "wait"): "operations_wait",
    ("task_query", "trace"): "operations_trace",
    ("task_query", "diagnostics"): "diagnostics_get",
    ("task_query", "activity"): "activity_list",
    ("process", "cancel"): "operations_cancel",
    ("process", "agent"): "agent_diagnostics",
    ("process", "search_start"): "searches_start",
    ("process", "search_get"): "searches_get",
    ("process", "search_cancel"): "searches_cancel",
    ("process", "validate"): "validation_run",
    ("process", "validation_get"): "validations_get",
    ("process", "validation_list"): "validations_list",
    ("process", "rch_job"): "routed_job_control",
    ("browser", "status"): "browser_status",
    ("browser", "open"): "browser_open",
    ("browser", "snapshot"): "browser_snapshot",
    ("browser", "action"): "browser_action",
    ("browser", "close"): "browser_close",
    ("computer", "status"): "computer_status",
    ("computer", "apps"): "computer_apps",
    ("computer", "open"): "computer_session_open",
    ("computer", "observe"): "computer_observe",
    ("computer", "action"): "computer_action",
    ("computer", "close"): "computer_session_close",
}


class UnifiedQuery(CodingArgs):
    action: str = Field(min_length=1, max_length=64)
    view: str = Field(default="", max_length=64)
    project: str = Field(default="", max_length=100)
    workspace_id: str = Field(default="", pattern=r"^(|[a-f0-9]{32})$")
    path: str = Field(default="", max_length=1024)
    offset: int | None = Field(default=None, ge=0, le=1048576)
    limit: int | None = Field(default=None, ge=1, le=2000)
    ids: list[str] = Field(default_factory=list, max_length=16)
    wait: int | None = Field(default=None, ge=0, le=MAX_WAIT_SECONDS)
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=128)
    args: dict[str, Any] = Field(default_factory=dict)


class UnifiedAct(CodingArgs):
    action: str = Field(min_length=1, max_length=64)
    view: str = Field(default="", max_length=64)
    project: str = Field(default="", max_length=100)
    workspace_id: str = Field(default="", pattern=r"^(|[a-f0-9]{32})$")
    path: str = Field(default="", max_length=1024)
    offset: int | None = Field(default=None, ge=0, le=1048576)
    limit: int | None = Field(default=None, ge=1, le=65536)
    expected_sha256: str = Field(default="", pattern=r"^(|new|[a-f0-9]{64})$")
    content: str | None = Field(default=None, max_length=1048576)
    edits: list[dict[str, Any]] | None = Field(default=None, max_length=20)
    command: str = Field(default="", max_length=65536)
    cwd: str = Field(default="", max_length=4096)
    target: str = Field(default="", pattern=r"^(|agent|vps:[a-f0-9]{32})$")
    timeout_seconds: int | None = Field(default=None, ge=1, le=86400)
    ids: list[str] = Field(default_factory=list, max_length=16)
    file: NativeFile | None = None
    wait: int | None = Field(default=None, ge=0, le=MAX_WAIT_SECONDS)
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=128)
    args: dict[str, Any] = Field(default_factory=dict)


@dataclass
class UnifiedPlan:
    unified_tool: str
    action: str
    view: str
    tool: str
    args: dict[str, Any]
    wait: int = 0
    local: dict[str, Any] | None = None
    help_for: dict[str, Any] | None = None


def _validation_error(exc: ValidationError) -> DevError:
    issues = [
        {"field": ".".join(map(str, err["loc"])), "message": err["msg"]}
        for err in exc.errors()
    ]
    return DevError(
        "INVALID_ARGUMENTS",
        "Unified tool arguments failed validation: " + "; ".join(
            f"{item['field']}: {item['message']}" if item["field"] else item["message"]
            for item in issues[:6]
        ),
        422,
        issues=issues,
    )


def _auto_view(name: str, action: str, flat: dict[str, Any]) -> str:
    if name == "query":
        if action == "project":
            return "open" if flat.get("project") else "list"
        if action == "job":
            return "get" if flat.get("ids") else "list"
        if action == "file":
            return "batch" if ("items" in flat or "paths" in flat) else "file"
        if action == "artifacts":
            return "get" if "artifact_id" in flat else "list"
        if action == "skills":
            return "read" if "skill_id" in flat else "list"
        if action == "conversations":
            return "get" if "conversation_id" in flat else "list"
    elif name == "act":
        if (
            action == "edit"
            and flat.get("content") is not None
            and not ({"edits", "changes"} & flat.keys())
        ):
            return "write"
    return ""


def _build_legacy_payload(
    unified_name: str,
    unified_action: str,
    chosen_view: str,
    target_tool: str,
    target_op: str | None,
    flat: dict[str, Any],
) -> dict[str, Any]:
    from shared.contracts import TOOLS
    from shared.core_contracts import CORE_ACTIONS

    rest = dict(flat)
    facade_key = (
        "workspace"
        if target_tool == "project_query"
        else "process"
        if target_tool == "task_query"
        else target_tool
    )
    advanced_backend = CORE_ACTIONS.get(facade_key, {}).get(target_op or "")
    target_fields = set(TOOLS[target_tool].model.model_fields)
    payload: dict[str, Any] = {}
    if target_op is not None and "operation" in target_fields:
        payload["operation"] = target_op

    if advanced_backend:
        outer = {"project", "workspace_id", "idempotency_key"}
        if target_tool == "write" and target_op == "import":
            outer.add("file")
        backend_fields = set(TOOLS[advanced_backend].model.model_fields)
        unknown = set(rest) - (outer | backend_fields)
        if unknown:
            raise DevError(
                "INVALID_ARGUMENTS",
                f"{unified_name}.{unified_action} ({chosen_view}) does not accept argument(s): "
                + ", ".join(sorted(unknown)),
                422,
            )
        for key in sorted(outer & rest.keys()):
            if key in target_fields:
                payload[key] = rest.pop(key)
        if rest:
            payload["options"] = rest
        # Validate both outer facade model and inner backend contract up front.
        try:
            TOOLS[target_tool].model.model_validate(payload)
            inner_check = dict(rest)
            for key in ("project", "workspace_id", "idempotency_key"):
                if key in backend_fields and payload.get(key):
                    inner_check[key] = payload[key]
            if target_tool == "write" and target_op == "import" and payload.get("file") is not None:
                inner_check["file"] = payload["file"]
            TOOLS[advanced_backend].model.model_validate(inner_check)
        except ValidationError as exc:
            raise _validation_error(exc) from None
        return payload

    leaf_name = _LEAF_TOOLS.get((target_tool, target_op))
    if leaf_name and leaf_name in TOOLS:
        leaf_fields = set(TOOLS[leaf_name].model.model_fields)
        allowed = set(leaf_fields)
        if "operation_id" in leaf_fields:
            allowed.discard("operation_id")
            allowed.add("operation_ids")
        if target_tool in {"task_query", "process"} and target_op in {"get", "wait"}:
            allowed.add("include_trace")
        unknown = set(rest) - allowed
        if unknown:
            raise DevError(
                "INVALID_ARGUMENTS",
                f"{unified_name}.{unified_action} ({chosen_view}) does not accept argument(s): "
                + ", ".join(sorted(unknown)),
                422,
            )
        options: dict[str, Any] = {}
        for key in list(rest):
            if key in target_fields and key not in {"operation", "options"}:
                payload[key] = rest.pop(key)
            else:
                options[key] = rest.pop(key)
        if options:
            if "options" not in target_fields:
                raise DevError(
                    "INVALID_ARGUMENTS",
                    f"{unified_name}.{unified_action} ({chosen_view}) does not accept argument(s): "
                    + ", ".join(sorted(options)),
                    422,
                )
            payload["options"] = options
    else:
        if target_tool == "read" and target_op == "file" and rest.get("offset") == 0:
            rest["offset"] = 1
        unknown = set(rest) - (target_fields - {"operation", "options"})
        if unknown:
            raise DevError(
                "INVALID_ARGUMENTS",
                f"{unified_name}.{unified_action} ({chosen_view}) does not accept argument(s): "
                + ", ".join(sorted(unknown)),
                422,
            )
        payload.update(rest)

    try:
        TOOLS[target_tool].model.model_validate(payload)
    except ValidationError as exc:
        raise _validation_error(exc) from None
    return payload


def translate(name: str, raw: dict[str, Any]) -> UnifiedPlan:
    if name not in UNIFIED_TOOLS:
        raise DevError("UNKNOWN_TOOL", f"Unknown unified tool {name!r}", 404)
    if not isinstance(raw, dict):
        raise DevError("INVALID_ARGUMENTS", "Arguments must be a JSON object", 422)

    model_cls = UnifiedQuery if name == "query" else UnifiedAct
    try:
        model = model_cls.model_validate(raw)
    except ValidationError as exc:
        raise _validation_error(exc) from None

    action_map = UNIFIED_ACTIONS[name].get(model.action)
    if not action_map:
        other = "act" if name == "query" else "query"
        hint = (
            f"; action {model.action!r} belongs to {other}"
            if model.action in UNIFIED_ACTIONS[other]
            else ""
        )
        raise DevError(
            "INVALID_ARGUMENTS",
            f"Unknown {name} action {model.action!r}{hint}. Call query(action='help') to inspect available actions.",
            422,
        )

    if not isinstance(model.args, dict):
        raise DevError("INVALID_ARGUMENTS", "args must be a JSON object", 422)

    if "operation" in model.args:
        raise DevError(
            "INVALID_ARGUMENTS",
            "args.operation is not allowed; action and view strictly select the target operation.",
            422,
        )
    if "options" in model.args:
        raise DevError(
            "INVALID_ARGUMENTS",
            "args.options is not allowed; supply action parameters directly in args.",
            422,
        )
    if "view" in model.args and not (name == "query" and model.action == "help"):
        raise DevError(
            "INVALID_ARGUMENTS",
            "Supply view at top-level rather than inside args.",
            422,
        )
    if {"ids", "operation_id", "operation_ids"} & model.args.keys():
        raise DevError(
            "INVALID_ARGUMENTS",
            "Supply operation identifiers via top-level ids=[...], not args.operation_id(s) or args.ids.",
            422,
        )
    if "file" in model.args:
        raise DevError(
            "INVALID_ARGUMENTS",
            "Supply file attachment at top-level (file=...), not inside args.",
            422,
        )
    if name == "query" and ({"capture_baseline", "baseline_paths"} & model.args.keys()):
        raise DevError(
            "INVALID_ARGUMENTS",
            "query is read-only and cannot capture a baseline; use act(action='baseline').",
            422,
        )

    supplied_top = {key for key in model.model_fields_set if key not in CONTROL_FIELDS}
    overlap = supplied_top & set(model.args.keys())
    if "offset" in supplied_top and "start_line" in model.args:
        overlap.add("offset/start_line")
    if "limit" in supplied_top and "max_lines" in model.args:
        overlap.add("limit/max_lines")
    if overlap:
        raise DevError(
            "INVALID_ARGUMENTS",
            "Ambiguous duplicate argument(s) provided both at top-level and in args: "
            + ", ".join(sorted(overlap)),
            422,
        )

    flat: dict[str, Any] = {}
    for key in supplied_top:
        val = getattr(model, key)
        if isinstance(val, NativeFile):
            val = val.model_dump(exclude_unset=True)
        flat[key] = val
    flat.update(copy.deepcopy(model.args))

    chosen_view = model.view or _auto_view(name, model.action, flat) or next(iter(action_map))
    if chosen_view not in action_map:
        raise DevError(
            "INVALID_ARGUMENTS",
            f"Unknown view {chosen_view!r} for {name}.{model.action}; valid views: {', '.join(action_map)}",
            422,
        )

    if "action" in model.args:
        route_key = (name, model.action)
        if route_key not in ALLOWED_ARGS_ACTION:
            raise DevError(
                "INVALID_ARGUMENTS",
                f"{name}.{model.action} does not accept args.action.",
                422,
            )
        allowed_views = ALLOWED_ARGS_ACTION[route_key]
        if allowed_views is not None and chosen_view not in allowed_views:
            raise DevError(
                "INVALID_ARGUMENTS",
                f"{name}.{model.action} (view={chosen_view!r}) does not accept args.action.",
                422,
            )

    if name == "query" and model.action == "help":
        allowed_help = {"project", "workspace_id", "tool", "action", "view", "detail"}
        extra_help = set(flat) - allowed_help
        if extra_help or any(not isinstance(v, str) for v in flat.values()):
            raise DevError(
                "INVALID_ARGUMENTS",
                "query(action='help') accepts only string args.{tool, action, view, detail}.",
                422,
            )
        if flat.get("detail", "brief") not in {"brief", "schema"}:
            raise DevError(
                "INVALID_ARGUMENTS",
                "help detail must be 'brief' or 'schema'.",
                422,
            )
        return UnifiedPlan(
            name,
            "help",
            "help",
            "project_query",
            {"operation": "help"},
            wait=0,
            help_for=flat,
        )

    if name == "query" and model.action == "mcp":
        allowed_mcp_q = {"alias", "tool"}
        extra_mcp_q = set(flat) - allowed_mcp_q
        if extra_mcp_q or any(not isinstance(v, str) for v in flat.values()):
            raise DevError(
                "INVALID_ARGUMENTS",
                "query(action='mcp') accepts only optional string args.{alias, tool}.",
                422,
            )
        return UnifiedPlan(
            name,
            "mcp",
            chosen_view,
            "mcp_discover",
            {k: v for k, v in flat.items() if v != ""},
            wait=0,
        )

    if name == "act" and model.action == "mcp":
        allowed_mcp_a = {"alias", "tool", "arguments", "idempotency_key"}
        extra_mcp_a = set(flat) - allowed_mcp_a
        if extra_mcp_a:
            raise DevError(
                "INVALID_ARGUMENTS",
                "act(action='mcp') accepts only args.{alias, tool, arguments} and optional idempotency_key.",
                422,
            )
        alias_val = flat.get("alias")
        tool_val = flat.get("tool")
        call_arguments = flat.get("arguments") if flat.get("arguments") is not None else {}
        if not isinstance(alias_val, str) or not alias_val or not isinstance(tool_val, str) or not tool_val:
            raise DevError(
                "INVALID_ARGUMENTS",
                "act(action='mcp') requires non-empty string args.alias and args.tool.",
                422,
            )
        if not isinstance(call_arguments, dict):
            raise DevError(
                "INVALID_ARGUMENTS",
                "act(action='mcp') requires args.arguments to be a JSON object.",
                422,
            )
        mcp_payload: dict[str, Any] = {
            "alias": alias_val,
            "tool": tool_val,
            "arguments": call_arguments,
        }
        if flat.get("idempotency_key"):
            mcp_payload["idempotency_key"] = flat["idempotency_key"]
        return UnifiedPlan(name, "mcp", chosen_view, "mcp_call", mcp_payload, wait=0)

    target_tool, target_op = action_map[chosen_view]

    if "ids" in flat:
        ids = flat.pop("ids")
        if not (
            (target_tool == "task_query" and target_op in {"get", "wait", "trace"})
            or (target_tool == "process" and target_op == "cancel")
        ):
            raise DevError(
                "INVALID_ARGUMENTS",
                f"{name}.{model.action} (view={chosen_view!r}) does not accept top-level ids.",
                422,
            )
        flat["operation_ids"] = list(ids)

    if name == "act" and model.action == "baseline" and chosen_view == "open":
        idem = flat.get("idempotency_key")
        if not isinstance(idem, str) or len(idem) < 8:
            raise DevError(
                "INVALID_ARGUMENTS",
                "act(action='baseline') requires a unique idempotency_key.",
                422,
            )
        flat["capture_baseline"] = True

    payload = _build_legacy_payload(
        name, model.action, chosen_view, target_tool, target_op, flat
    )
    if model.wait is not None:
        wait = model.wait
    else:
        default_wait = 0 if name == "query" or model.action in NO_WAIT_ACTIONS else 10
        wait = default_wait
    return UnifiedPlan(name, model.action, chosen_view, target_tool, payload, wait=wait)


def build_query_description(actions: list[str], *, on_demand_mcp_aliases: list[str] | None = None) -> str:
    parts = [
        "Read authorized workspace/project data and original operation receipts without side effects.",
    ]
    if "project" in actions:
        parts.append(
            "project defaults to list (without project) or open (with project); view='tests' lists configured test recipes."
        )
    if "file" in actions:
        parts.append("file reads one path or batch args.items.")
    if "job" in actions:
        parts.append(
            "job defaults to list (without ids) or get (with ids); pass args.output_offset for log continuation."
        )
    if "vps" in actions:
        parts.append("vps lists saved Runner OpenSSH VPS targets.")
    if "mcp" in actions:
        joined = ", ".join(on_demand_mcp_aliases or ["external"])
        parts.append(
            f"mcp inspects on-demand external MCP schemas ({joined}) ONLY when explicitly requested by the user (do not call proactively)."
        )
    parts.append("Call query(action='help', args={tool, action, view, detail}) for parameters and examples.")
    return " ".join(parts)


def build_act_description(actions: list[str], *, on_demand_mcp_aliases: list[str] | None = None) -> str:
    parts = [
        "Mutate authorized project files or run operations. Supply a unique idempotency_key per mutation; observe pending/uncertain work via query(action='job', ids=[...]).",
    ]
    if "exec" in actions:
        parts.append(
            "exec runs shell commands, git (args={action:'git', argv:['git',...]}), tests (args={action:'test', task:'unit'} or args={action:'test', argv:['bash','scripts/test.sh']}), or whole-VPS SSH (target='vps:<id>')."
        )
    if "session" in actions:
        parts.append(
            "session manages persistent shells and PTYs (views: open, exec, read, write, resize, signal, status, close)."
        )
    if "vps_tmux_probe" in actions or "vps_stage" in actions:
        parts.append(
            "vps_tmux_probe checks remote tmux capability; vps_stage uploads SHA-256-verified artifacts over Runner OpenSSH SFTP."
        )
    if "edit" in actions:
        parts.append("baseline captures pre-edit snapshots; edit applies SHA-checked replacements or writes.")
    if "mcp" in actions:
        joined = ", ".join(on_demand_mcp_aliases or ["external"])
        parts.append(
            f"mcp invokes an on-demand external MCP tool in ({joined}) via args={{alias, tool, arguments}} ONLY when explicitly requested by the user."
        )
    return " ".join(parts)


def compact_unified_definitions(
    workspace_scope: str,
    visible: dict[str, dict[str, list[str]]] | None = None,
    *,
    on_demand_mcp_aliases: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Build capability-filtered `query` + `act` tool definitions."""
    schemes = [{"type": "oauth2", "scopes": [workspace_scope]}]
    str_s: dict[str, Any] = {"type": "string"}
    int_s: dict[str, Any] = {"type": "integer", "minimum": 0}
    query_actions = sorted((visible or {}).get("query", UNIFIED_ACTIONS["query"]))
    act_actions = sorted((visible or {}).get("act", UNIFIED_ACTIONS["act"]))

    definitions: list[dict[str, Any]] = []
    if query_actions:
        query_schema: dict[str, Any] = {
            "type": "object",
            "additionalProperties": False,
            "required": ["action"],
            "properties": {
                "action": {"type": "string", "enum": query_actions},
                "view": str_s,
                "project": str_s,
                "workspace_id": {"type": "string", "pattern": "^(|[a-f0-9]{32})$"},
                "path": str_s,
                "offset": int_s,
                "limit": {"type": "integer", "minimum": 1},
                "ids": {"type": "array", "items": str_s, "maxItems": 16},
                "wait": {"type": "integer", "minimum": 0, "maximum": MAX_WAIT_SECONDS},
                "idempotency_key": str_s,
                "args": {"type": "object", "additionalProperties": True},
            },
        }
        definitions.append(
            {
                "name": "query",
                "description": build_query_description(query_actions, on_demand_mcp_aliases=on_demand_mcp_aliases),
                "inputSchema": query_schema,
                "annotations": {
                    "readOnlyHint": True,
                    "destructiveHint": False,
                    "idempotentHint": True,
                    "openWorldHint": False,
                },
                "securitySchemes": schemes,
                "_meta": {"securitySchemes": schemes, "codepier/authorizationMode": "workspace"},
            }
        )

    if act_actions:
        act_props: dict[str, Any] = {
            "action": {"type": "string", "enum": act_actions},
            "view": str_s,
            "project": str_s,
            "workspace_id": {"type": "string", "pattern": "^(|[a-f0-9]{32})$"},
            "path": str_s,
            "expected_sha256": {"type": "string", "pattern": "^(|new|[a-f0-9]{64})$"},
            "content": str_s,
            "edits": {
                "type": "array",
                "maxItems": 20,
                "items": {
                    "type": "object",
                    "required": ["old_text", "new_text"],
                    "properties": {"old_text": str_s, "new_text": str_s},
                },
            },
            "command": str_s,
            "cwd": str_s,
            "target": {"type": "string", "pattern": "^(|agent|vps:[a-f0-9]{32})$"},
            "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 86400},
            "ids": {"type": "array", "items": str_s, "maxItems": 16},
            "wait": {"type": "integer", "minimum": 0, "maximum": MAX_WAIT_SECONDS},
            "idempotency_key": {"type": "string", "minLength": 8, "maxLength": 128},
            "args": {"type": "object", "additionalProperties": True},
        }
        act_meta: dict[str, Any] = {
            "securitySchemes": schemes,
            "codepier/authorizationMode": "workspace",
        }
        if "import" in act_actions:
            act_props["file"] = NativeFile.model_json_schema()
            act_meta["openai/fileParams"] = ["file"]
        if "exec" in act_actions:
            act_props["args"]["description"] = (
                "For exec tests use args.action='test' with exactly one of argv or task."
            )
        act_schema: dict[str, Any] = {
            "type": "object",
            "additionalProperties": False,
            "required": ["action"],
            "properties": act_props,
        }
        if "exec" in act_actions:
            from shared.core_contracts import Exec
            properties = Exec.model_json_schema()["properties"]
            act_schema["if"] = {"properties": {"action": {"const": "exec"}}}
            act_schema["then"] = {"properties": {"args": {
                "properties": {k: properties[k] for k in ("action", "argv", "task")},
                "propertyNames": {"enum": list(properties)},
            }}}
        definitions.append(
            {
                "name": "act",
                "description": build_act_description(act_actions, on_demand_mcp_aliases=on_demand_mcp_aliases),
                "inputSchema": act_schema,
                "annotations": {
                    "readOnlyHint": False,
                    "destructiveHint": True,
                    "idempotentHint": True,
                    "openWorldHint": True,
                },
                "securitySchemes": schemes,
                "_meta": act_meta,
            }
        )
    return definitions
