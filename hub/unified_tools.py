"""Capability-filtered discovery, help, and execution adapter for unified `query`/`act` MCP calls."""

from __future__ import annotations

import copy
import math
import time
from typing import Any

from hub import iam
from hub.principal import refresh_principal
from shared.unified_contracts import (
    UNIFIED_ACTIONS,
    UnifiedPlan,
    compact_unified_definitions,
    translate,
)
from shared.util import DevError
from shared.workspace_contracts import WORKSPACE_SCOPE

_OP_ID = "a" * 32
_SHA = "b" * 64
_KEY = "example-unique-idempotency-key"
_PROJECT = "codepier"
_VPS = "vps:" + ("c" * 32)

_EXAMPLES: dict[tuple[str, str, str], dict[str, Any]] = {
    ("query", "project", "list"): {"action": "project"},
    ("query", "project", "open"): {"action": "project", "project": _PROJECT},
    ("query", "project", "tests"): {"action": "project", "view": "tests", "project": _PROJECT},
    ("query", "file", "file"): {"action": "file", "project": _PROJECT, "path": "README.md", "limit": 120},
    ("query", "file", "batch"): {
        "action": "file",
        "project": _PROJECT,
        "args": {"items": [{"path": "README.md", "offset": 1, "limit": 60}]},
    },
    ("query", "tree", "tree"): {"action": "tree", "project": _PROJECT, "args": {"depth": 2}},
    ("query", "knowledge", "query"): {
        "action": "knowledge",
        "project": _PROJECT,
        "args": {"query": "Runtime"},
    },
    ("query", "changes", "changes"): {
        "action": "changes",
        "project": _PROJECT,
        "args": {"baseline_ref": _OP_ID},
    },
    ("query", "job", "list"): {"action": "job", "project": _PROJECT, "limit": 10},
    ("query", "job", "get"): {
        "action": "job",
        "ids": [_OP_ID],
        "args": {"output_offset": 0, "output_limit": 8000},
    },
    ("query", "job", "wait"): {
        "action": "job",
        "view": "wait",
        "ids": [_OP_ID],
        "args": {"wait_seconds": 5, "after_output_seq": 1},
    },
    ("query", "vps", "list"): {"action": "vps"},
    ("query", "mcp", "inspect"): {"action": "mcp", "args": {"alias": "service"}},
    ("act", "baseline", "open"): {
        "action": "baseline",
        "project": _PROJECT,
        "idempotency_key": _KEY,
    },
    ("act", "edit", "edit"): {
        "action": "edit",
        "project": _PROJECT,
        "path": "README.md",
        "expected_sha256": _SHA,
        "edits": [{"old_text": "Old", "new_text": "New"}],
        "idempotency_key": _KEY,
    },
    ("act", "edit", "write"): {
        "action": "edit",
        "project": _PROJECT,
        "path": "notes.md",
        "expected_sha256": "new",
        "content": "# Notes\n",
        "idempotency_key": _KEY,
    },
    ("act", "exec", "run"): {
        "action": "exec",
        "project": _PROJECT,
        "args": {"action": "test", "task": "smoke"},
        "idempotency_key": _KEY,
    },
    ("act", "session", "open"): {
        "action": "session",
        "view": "open",
        "target": _VPS,
        "args": {"mode": "pty", "persistence": "tmux"},
        "idempotency_key": _KEY,
    },
    ("act", "session", "status"): {
        "action": "session",
        "view": "status",
        "args": {"session_id": _OP_ID},
    },
    ("act", "vps_tmux_probe", "probe"): {
        "action": "vps_tmux_probe",
        "target": _VPS,
        "idempotency_key": _KEY,
    },
    ("act", "vps_stage", "stage"): {
        "action": "vps_stage",
        "project": _PROJECT,
        "target": _VPS,
        "args": {"artifact_id": _OP_ID},
        "idempotency_key": _KEY,
    },
    ("act", "cancel", "cancel"): {"action": "cancel", "ids": [_OP_ID]},
    ("act", "rch_job", "control"): {
        "action": "rch_job",
        "project": _PROJECT,
        "args": {"original_operation_id": _OP_ID, "action": "observe"},
        "idempotency_key": _KEY,
    },
    ("act", "lsp", "query"): {
        "action": "lsp",
        "project": _PROJECT,
        "path": "hub/mcp.py",
        "args": {"action": "definition", "line": 1, "column": 1},
        "idempotency_key": _KEY,
    },
    ("act", "mcp", "call"): {
        "action": "mcp",
        "args": {"alias": "service", "tool": "tool_name", "arguments": {}},
        "idempotency_key": _KEY,
    },
}

_GUIDES: dict[tuple[str, str], str] = {
    ("query", "project"): (
        "Without project, defaults to view='list'. With project, defaults to view='open' (read-only; "
        "use act(action='baseline') to capture a pre-edit baseline). Use view='tests' to list configured test commands."
    ),
    ("query", "file"): "Read a single file (path, offset, limit) or batch multiple files via args.items.",
    ("query", "tree"): "List .gitignore-filtered project directory entries; pass args.include_ignored=true for all files.",
    ("query", "knowledge"): "Query the SHA-256-rechecked Project Knowledge Map without executing code or models.",
    ("query", "job"): (
        "Without ids, defaults to view='list'. With ids=[...], defaults to view='get'. "
        "Use args.after_output_seq while running and args.output_offset for exact character-range continuation."
    ),
    ("query", "vps"): "List saved Runner-owned OpenSSH VPS targets visible to this workspace connection.",
    ("query", "mcp"): (
        "Inspect on-demand external MCP namespaces and tool schemas (pass args.alias to inspect tools in a namespace). "
        "Do NOT call proactively; invoke ONLY when the user explicitly requests that external MCP service."
    ),
    ("act", "exec"): (
        "Run one-shot execution: supply command for shell (or whole-VPS SSH with target='vps:<id>'), "
        "args={action:'git', argv:['git',...]} for Git. For tests use args={action:'test', task:'unit'} "
        "or args={action:'test', argv:['bash','scripts/test.sh']}. "
        "Observe pending work via query(action='job', ids=[operation_id])."
    ),
    ("act", "session"): (
        "Operate persistent shells or interactive PTYs on the original local or saved VPS target "
        "(views: open, exec, read, write, resize, signal, status, close)."
    ),
    ("act", "vps_tmux_probe"): "Probe verified tmux availability and version on an authorized saved VPS over Runner OpenSSH.",
    ("act", "vps_stage"): "Stage an immutable registered artifact to an authorized VPS over Runner OpenSSH batch SFTP with SHA-256 readback verification.",
    ("act", "cancel"): "Request cooperative cancellation for operation IDs (ids=[...]) or incremental searches (view='search').",
    ("act", "rch_job"): "Observe, recover, or cancel an original RCH test job (args.original_operation_id) without replaying the test.",
    ("act", "lsp"): "Run a language-server query (args.action: definition, references, hover, symbols) on an execution-authorized project.",
    ("act", "mcp"): "Invoke an authorized on-demand external MCP tool via args={alias, tool, arguments} after inspecting its schema with query(action='mcp').",
}


def strip_schema_prose(node: Any) -> Any:
    """Remove verbose prose descriptions/titles while keeping validation constraints."""
    if isinstance(node, list):
        return [strip_schema_prose(item) for item in node]
    if not isinstance(node, dict):
        return node
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key in {"title", "description"}:
            continue
        if key in {"properties", "$defs", "patternProperties"} and isinstance(value, dict):
            out[key] = {k: strip_schema_prose(v) for k, v in value.items()}
        else:
            out[key] = strip_schema_prose(value)
    return out


def apply_schema_mode(definitions: list[dict[str, Any]], tool_descriptions: str = "full") -> list[dict[str, Any]]:
    if tool_descriptions == "full":
        return definitions
    slimmed = []
    for item in definitions:
        entry = copy.deepcopy(item)
        if tool_descriptions == "short":
            if entry["name"] != "get_profile":
                entry.pop("outputSchema", None)
            entry["inputSchema"] = strip_schema_prose(entry["inputSchema"])
            if len(entry.get("description", "")) > 240:
                entry["description"] = entry["description"][:237].rstrip() + "..."
        slimmed.append(entry)
    return slimmed


@iam.read_decision
def on_demand_mcp_aliases(store, principal, *, gateway_enabled: bool | None = None) -> list[str]:
    import os
    from hub.gateway.policy import visible_entries

    enabled = (os.getenv("CODEPIER_MCP_GATEWAY", "1") == "1") if gateway_enabled is None else gateway_enabled
    if not enabled:
        return []
    entries = visible_entries(store, principal)
    return sorted({binding["alias"] for binding, _, loading in entries if loading == "on_demand"})


@iam.read_decision
def connection_capabilities(store, principal, *, gateway_enabled: bool | None = None) -> dict[str, bool]:
    from hub.permissions import principal_policy

    principal = refresh_principal(store, principal)
    policy = principal_policy(store, principal)
    scopes = set(principal.scopes)
    admin = bool(principal.admin)
    has_project_read = admin or any("read" in r.actions for r in policy.project_rules)
    has_project_write = admin or any("write" in r.actions for r in policy.project_rules)
    has_project_execute = admin or any("execute" in r.actions for r in policy.project_rules)
    has_vps = admin or bool(policy.vps_rules)
    has_sources = admin or any("read" in r.actions for r in policy.source_rules)
    has_project_create = (
        admin
        or ("projects.create" in scopes)
        or any("projects.create" in r.actions for r in policy.source_rules)
    )
    has_computer = ("computer" in scopes) or any(
        "computer" in r.actions for r in policy.project_rules
    )
    has_on_demand_mcp = bool(on_demand_mcp_aliases(store, principal, gateway_enabled=gateway_enabled))
    return {
        "read": "read" in scopes,
        "project_read": has_project_read,
        "project_write": has_project_write,
        "project_execute": has_project_execute,
        "vps": has_vps,
        "execute_any": has_project_execute or has_vps,
        "sources": has_sources,
        "project_create": has_project_create,
        "computer": has_computer,
        "on_demand_mcp": has_on_demand_mcp,
    }


def visible_directory(store=None, principal=None, *, gateway_enabled: bool | None = None) -> dict[str, dict[str, list[str]]]:
    if store is None or principal is None:
        return {
            tool: {act: list(views) for act, views in acts.items() if act != "mcp"}
            for tool, acts in UNIFIED_ACTIONS.items()
        }
    caps = connection_capabilities(store, principal, gateway_enabled=gateway_enabled)
    visible: dict[str, dict[str, list[str]]] = {"query": {}, "act": {}}
    if not caps["read"]:
        return visible

    for act, views in UNIFIED_ACTIONS["query"].items():
        if act == "mcp" and not caps["on_demand_mcp"]:
            continue
        if act == "execution_options" and not caps["project_execute"]:
            continue
        if act == "sources" and not caps["sources"]:
            continue
        if act in {
            "file",
            "tree",
            "knowledge",
            "changes",
            "history",
            "symbols",
            "artifacts",
            "search",
            "skills",
            "tasks",
            "worktrees",
        } and not caps["project_read"]:
            continue
        if act == "project" and not caps["project_read"]:
            visible["query"][act] = ["list", "dashboard"]
            continue
        if act == "job" and not caps["project_read"]:
            visible["query"][act] = ["list", "get", "wait", "trace", "diagnostics", "activity"]
            continue
        visible["query"][act] = list(views)

    for act, views in UNIFIED_ACTIONS["act"].items():
        if act in {
            "edit",
            "restore",
            "checkpoint",
            "import",
            "artifact",
            "knowledge",
            "baseline",
        } and not caps["project_write"]:
            continue
        if act in {"worktree", "rch_job", "validate", "lsp"} and not caps["project_execute"]:
            continue
        if act in {"exec", "session", "cancel"} and not caps["execute_any"]:
            continue
        if act in {"vps_tmux_probe", "vps_stage"} and not caps["vps"]:
            continue
        if act == "project_create" and not caps["project_create"]:
            continue
        if act == "gui" and not caps["computer"]:
            continue
        if act == "mcp" and not caps["on_demand_mcp"]:
            continue
        visible["act"][act] = list(views)

    return visible


def catalog_definitions(
    base_native: list[dict[str, Any]],
    builtin_tools: str = "all",
    *,
    store=None,
    principal=None,
    gateway_enabled: bool | None = None,
) -> list[dict[str, Any]]:
    if builtin_tools != "compact":
        return base_native
    visible = visible_directory(store, principal, gateway_enabled=gateway_enabled)
    on_demand_aliases = (
        on_demand_mcp_aliases(store, principal, gateway_enabled=gateway_enabled)
        if (store is not None and principal is not None)
        else None
    )
    unified = compact_unified_definitions(
        WORKSPACE_SCOPE, visible=visible, on_demand_mcp_aliases=on_demand_aliases
    )
    profile_tools = [copy.deepcopy(t) for t in base_native if t["name"] == "get_profile"]
    return [*unified, *profile_tools]


def unified_instructions(store, principal, *, gateway_enabled: bool | None = None) -> str:
    visible = visible_directory(store, principal, gateway_enabled=gateway_enabled)
    q_acts = visible["query"]
    a_acts = visible["act"]
    parts = [
        "CodePier is a tool bridge for this authenticated Workspace/Profile connection. "
        "Resource authority is fixed by the connection and rechecked on every call; discovery grants no authority. "
        "Paths and cwd are project-relative."
    ]
    if "project" in q_acts:
        parts.append(
            "Use query(action='project') to list projects, query(action='project', project='<alias>') to open rules/context, "
            "and query(action='project', view='tests', project='<alias>') to inspect configured test commands."
        )
    if "baseline" in a_acts and "edit" in a_acts:
        parts.append(
            "Capture a baseline with act(action='baseline', project=..., idempotency_key=...) before editing, "
            "and pass read SHA-256 values to act(action='edit', ...)."
        )
    if "exec" in a_acts:
        parts.append(
            "Use act(action='exec') with args={action:'git', argv:['git',...]} for Git, and "
            "args={action:'test', task:'<name>'} or args={action:'test', argv:['bash','scripts/test.sh']} for tests. "
            "Mandatory RCH test hooks retain their original job; recover via act(action='rch_job') and never replay an uncertain test."
        )
    if "vps" in q_acts:
        parts.append(
            "Use query(action='vps') to list saved Runner OpenSSH VPS targets (target='vps:<id>'); "
            "VPS execution needs no dummy local project and does not grant execution on read-only local projects."
        )
    if "session" in a_acts:
        parts.append(
            "All interactive shell/PTY operations (including status and read) use act(action='session', view=...)."
        )
    if "vps_tmux_probe" in a_acts:
        parts.append(
            "Use act(action='vps_tmux_probe', target='vps:<id>') to probe remote tmux support and act(action='vps_stage', ...) for verified SFTP staging."
        )
    if "job" in q_acts:
        parts.append(
            "Observe durable operation_id receipts with query(action='job', ids=[...]) (pass args.output_offset for log pagination); "
            + ("cancel with act(action='cancel', ids=[...]); " if "cancel" in a_acts else "")
            + "never replay an uncertain mutation with a new idempotency_key."
        )
    if "mcp" in q_acts:
        aliases = ", ".join(on_demand_mcp_aliases(store, principal, gateway_enabled=gateway_enabled))
        parts.append(
            f"On-demand external MCP namespaces ({aliases}) are available via query(action='mcp', args={{alias}}) and act(action='mcp', args={{alias, tool, arguments}}); invoke ONLY when explicitly requested by the user."
        )
    parts.append("Use query(action='help', args={tool, action, view, detail}) for parameters and schemas.")
    return " ".join(parts)


_QUERY_TOP_FIELDS = frozenset(
    {"project", "workspace_id", "path", "offset", "limit", "ids", "idempotency_key"}
)
_ACT_TOP_FIELDS = frozenset(
    {
        "project",
        "workspace_id",
        "path",
        "expected_sha256",
        "content",
        "edits",
        "command",
        "cwd",
        "target",
        "timeout_seconds",
        "ids",
        "file",
        "idempotency_key",
    }
)
_SESSION_VIEW_ALLOWED: dict[str, set[str]] = {
    "open": {
        "project",
        "workspace_id",
        "target",
        "execution_device_id",
        "mode",
        "persistence",
        "tmux_session_id",
        "shell",
        "cwd",
        "env",
        "rows",
        "cols",
    },
    "exec": {"command", "timeout_seconds"},
    "read": {"cursor", "limit"},
    "write": {"data", "data_base64"},
    "resize": {"rows", "cols"},
    "signal": {"signal"},
    "status": set(),
    "close": set(),
}


def _build_view_schemas(
    chosen_tool: str,
    req_action: str,
    view: str,
    target_tool: str,
    target_op: str | None,
    backend: str,
) -> tuple[dict[str, Any], dict[str, Any], list[str], list[str]]:
    import json
    from shared.contracts import TOOLS, _compact_input_schema
    from shared.unified_contracts import MAX_WAIT_SECONDS, NO_WAIT_ACTIONS

    if chosen_tool == "query" and req_action == "help":
        args_props: dict[str, Any] = {
            "tool": {"type": "string", "enum": ["query", "act"]},
            "action": {"type": "string", "maxLength": 64},
            "view": {"type": "string", "maxLength": 64},
            "detail": {"type": "string", "enum": ["brief", "schema"], "default": "brief"},
        }
        top_props: dict[str, Any] = {
            "project": {"type": "string", "maxLength": 100},
            "workspace_id": {"type": "string", "pattern": "^(|[a-f0-9]{32})$"},
        }
        args_schema: dict[str, Any] = {
            "type": "object",
            "additionalProperties": False,
            "properties": args_props,
        }
        input_schema: dict[str, Any] = {
            "type": "object",
            "additionalProperties": False,
            "required": ["action"],
            "properties": {
                "action": {"type": "string", "const": "help"},
                "view": {"type": "string", "const": "help"},
                **top_props,
                "args": args_schema,
            },
        }
        return input_schema, args_schema, sorted(top_props), []

    raw = _compact_input_schema(TOOLS[backend].model.model_json_schema())
    props: dict[str, Any] = copy.deepcopy(raw.get("properties", {}))
    req: set[str] = set(raw.get("required", []))
    defs: dict[str, Any] = copy.deepcopy(raw.get("$defs", {}))

    for forbidden in ("operation", "options"):
        props.pop(forbidden, None)
        req.discard(forbidden)

    if "operation_id" in props:
        props.pop("operation_id", None)
        req.discard("operation_id")
        props["ids"] = {
            "type": "array",
            "items": {"type": "string", "minLength": 1, "maxLength": 100},
            "minItems": 1,
            "maxItems": 16,
        }
        req.add("ids")
        if chosen_tool == "query" and req_action == "job" and view in {"get", "wait"}:
            props["include_trace"] = {"type": "boolean", "default": False}

    if chosen_tool == "query":
        for ro_forbidden in ("capture_baseline", "baseline_paths"):
            props.pop(ro_forbidden, None)
            req.discard(ro_forbidden)

    if (chosen_tool, req_action, view) == ("act", "baseline", "open"):
        props.pop("capture_baseline", None)
        req.discard("capture_baseline")
        props["idempotency_key"] = {"type": "string", "minLength": 8, "maxLength": 128}
        req.add("idempotency_key")

    if (chosen_tool, req_action, view) == ("query", "file", "file"):
        req.add("path")

    if (chosen_tool, req_action, view) == ("act", "edit", "write"):
        props.pop("file", None)
        req.discard("file")
        req.add("path")

    if target_tool == "conversations":
        if view in {"list", "get"}:
            for assoc_only in ("identity", "resources", "operations"):
                props.pop(assoc_only, None)
                req.discard(assoc_only)
            if view == "get":
                req.add("conversation_id")

    if target_tool == "session":
        keep = {"session_id", "yield_seconds", "idempotency_key"} | _SESSION_VIEW_ALLOWED.get(
            view, set()
        )
        props = {k: val for k, val in props.items() if k in keep}
        req &= set(props)
        if view == "open":
            props.pop("session_id", None)
            req.discard("session_id")
            props["idempotency_key"] = {"type": "string", "minLength": 8, "maxLength": 128}
            req.add("idempotency_key")
        else:
            props["session_id"] = {"type": "string", "pattern": "^[a-f0-9]{32}$"}
            req.add("session_id")
            if view not in {"read", "status"}:
                props["idempotency_key"] = {"type": "string", "minLength": 8, "maxLength": 128}
                req.add("idempotency_key")
            if view == "exec":
                req.add("command")

    top_candidates = _QUERY_TOP_FIELDS if chosen_tool == "query" else _ACT_TOP_FIELDS
    top_props = {k: props[k] for k in list(props) if k in top_candidates}
    top_req = sorted(req & set(top_props))
    args_props = {k: props[k] for k in list(props) if k not in top_candidates}
    args_req = sorted(req & set(args_props))

    args_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": args_props,
    }
    if args_req:
        args_schema["required"] = args_req
    if defs and "$ref" in json.dumps(args_props):
        args_schema["$defs"] = copy.deepcopy(defs)

    call_props: dict[str, Any] = {
        "action": {"type": "string", "const": req_action},
        "view": {"type": "string", "const": view},
        **top_props,
    }
    if chosen_tool == "act" and req_action not in NO_WAIT_ACTIONS:
        call_props["wait"] = {"type": "integer", "minimum": 0, "maximum": MAX_WAIT_SECONDS}
    if args_props:
        inner_args = {k: val for k, val in args_schema.items() if k != "$defs"}
        call_props["args"] = inner_args

    call_req = ["action", *top_req]
    if args_req:
        call_req.append("args")
    input_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": call_req,
        "properties": call_props,
    }
    if defs and "$ref" in json.dumps(call_props):
        input_schema["$defs"] = copy.deepcopy(defs)
    return input_schema, args_schema, sorted(top_props), top_req


def unified_help(store, principal, help_for: dict[str, Any]) -> dict[str, Any]:
    from shared.contracts import TOOLS
    from shared.core_contracts import CORE_ACTIONS
    from shared.unified_contracts import _LEAF_TOOLS

    if store is None or principal is None:
        visible = {
            tool: {act: list(views) for act, views in acts.items()}
            for tool, acts in UNIFIED_ACTIONS.items()
        }
    else:
        visible = visible_directory(store, principal)
    req_tool = help_for.get("tool", "")
    req_action = help_for.get("action", "")
    req_view = help_for.get("view", "")
    detail = help_for.get("detail", "brief")

    if not req_tool and not req_action and not req_view:
        examples = {
            f"{t}.{a}.{v}": ex
            for (t, a, v), ex in _EXAMPLES.items()
            if v in visible.get(t, {}).get(a, ())
        }
        return {
            "catalog": visible,
            "defaults": {
                "query.project": "list (without project) | open (with project)",
                "query.job": "list (without ids) | get (with ids)",
                "query.file": "file (single path) | batch (args.items or args.paths)",
                "act.edit": "edit (edits/changes) | write (content without edits)",
            },
            "examples": examples,
            "note": (
                "Action-specific parameters go in args. action/view strictly select the underlying operation; "
                "args.operation and duplicate top-level/args fields are rejected."
            ),
        }

    if req_tool and req_tool not in {"query", "act"}:
        raise DevError("INVALID_ARGUMENTS", "help args.tool must be 'query' or 'act'.", 422)

    tools_to_search = [req_tool] if req_tool else [t for t in ("query", "act") if req_action in visible.get(t, {})]
    if not tools_to_search:
        raise DevError(
            "INVALID_ARGUMENTS",
            f"Action {req_action!r} is not available for this connection.",
            422,
        )
    chosen_tool = tools_to_search[0]
    if not req_action:
        return {
            "tool": chosen_tool,
            "actions": visible.get(chosen_tool, {}),
            "guides": {
                act: _GUIDES[(chosen_tool, act)]
                for act in visible.get(chosen_tool, {})
                if (chosen_tool, act) in _GUIDES
            },
        }

    allowed_views = visible.get(chosen_tool, {}).get(req_action)
    if not allowed_views:
        raise DevError(
            "INVALID_ARGUMENTS",
            f"{chosen_tool}.{req_action} is not available for this connection.",
            422,
        )
    if req_view and req_view not in allowed_views:
        raise DevError(
            "INVALID_ARGUMENTS",
            f"View {req_view!r} is not available for {chosen_tool}.{req_action}; valid views: {', '.join(allowed_views)}",
            422,
        )
    views_out: dict[str, Any] = {}
    for v in ([req_view] if req_view else allowed_views):
        target_tool, target_op = UNIFIED_ACTIONS[chosen_tool][req_action][v]
        facade_key = (
            "workspace"
            if target_tool == "project_query"
            else "process"
            if target_tool == "task_query"
            else target_tool
        )
        backend = (
            CORE_ACTIONS.get(facade_key, {}).get(target_op or "")
            or _LEAF_TOOLS.get((target_tool, target_op))
            or target_tool
        )
        entry: dict[str, Any] = {
            "view": v,
            "scope": TOOLS[backend].scope if backend in TOOLS else "read",
        }
        if (chosen_tool, req_action, v) in _EXAMPLES:
            entry["example"] = _EXAMPLES[(chosen_tool, req_action, v)]
        if detail == "schema" and backend in TOOLS:
            input_schema, args_schema, top_fields, top_req = _build_view_schemas(
                chosen_tool, req_action, v, target_tool, target_op, backend
            )
            entry["topLevelFields"] = top_fields
            if top_req:
                entry["requiredTopLevel"] = top_req
            entry["inputSchema"] = input_schema
            entry["argsSchema"] = args_schema
        elif detail == "schema" and target_tool in {"mcp_discover", "mcp_call"}:
            from hub.gateway.catalog import call_definition, discover_definition

            aliases = (
                on_demand_mcp_aliases(store, principal)
                if (store is not None and principal is not None)
                else []
            )
            entry["authorizedAliases"] = aliases
            raw_def = (
                discover_definition(aliases or ["mcp"])
                if target_tool == "mcp_discover"
                else call_definition(aliases or ["mcp"])
            )
            args_schema = copy.deepcopy(raw_def["inputSchema"])
            if target_tool == "mcp_call":
                top_key = args_schema["properties"].pop("idempotency_key", None)
                entry["topLevelFields"] = ["idempotency_key"]
                entry["inputSchema"] = {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["action", "args"],
                    "properties": {
                        "action": {"type": "string", "const": req_action},
                        "view": {"type": "string", "const": v},
                        "idempotency_key": top_key
                        or {"type": "string", "minLength": 8, "maxLength": 128},
                        "args": args_schema,
                    },
                }
            else:
                entry["topLevelFields"] = []
                entry["inputSchema"] = {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["action"],
                    "properties": {
                        "action": {"type": "string", "const": req_action},
                        "view": {"type": "string", "const": v},
                        "args": args_schema,
                    },
                }
            entry["argsSchema"] = args_schema
        views_out[v] = entry

    return {
        "tool": chosen_tool,
        "action": req_action,
        "guide": _GUIDES.get((chosen_tool, req_action), ""),
        "views": views_out,
    }


_STRING_NEXT_MAP: dict[str, str] = {
    "task_query": "query",
    "operations_wait": "query",
    "operations_get": "query",
    "project_query": "query",
    "searches_get": "query",
    "fs_read": "query",
    "skills_list": "query",
    "skills_read": "query",
    "tasks_list": "query",
    "project_knowledge_query": "query",
    "project_knowledge_build": "act",
    "shell_exec": "act",
    "exec": "act",
    "computer_observe": "act",
    "computer_session_open": "act",
}

_REVERSE_UNIFIED: dict[tuple[str, str | None], tuple[str, str, str]] = {}
for _utool, _uacts in UNIFIED_ACTIONS.items():
    for _uact, _uviews in _uacts.items():
        for _uview, _target_pair in _uviews.items():
            _REVERSE_UNIFIED.setdefault(_target_pair, (_utool, _uact, _uview))


def _pack_unified_arguments(
    utool: str,
    uact: str,
    uview: str,
    flat_args: dict[str, Any],
) -> dict[str, Any]:
    top_candidates = _QUERY_TOP_FIELDS if utool == "query" else _ACT_TOP_FIELDS
    default_view = next(iter(UNIFIED_ACTIONS[utool][uact]))
    out: dict[str, Any] = {"action": uact}
    if uview != default_view and not (
        utool == "query"
        and (
            (uact == "project" and uview == "open" and flat_args.get("project"))
            or (uact == "job" and uview == "get" and flat_args.get("ids"))
        )
    ):
        out["view"] = uview
    elif utool == "query" and uact == "job" and uview in {"get", "wait"}:
        out["view"] = uview

    nested: dict[str, Any] = {}
    for k, val in flat_args.items():
        if val == "" or val is None or val == []:
            continue
        if k in top_candidates:
            out[k] = val
        else:
            nested[k] = val
    if nested:
        out["args"] = nested
    return out


def _to_unified_call(call: Any) -> Any:
    from shared.unified_contracts import _LEAF_TOOLS

    if not isinstance(call, dict) or not isinstance(call.get("arguments"), dict):
        return call
    field = "name" if "name" in call else ("tool" if "tool" in call else None)
    if field is None or not isinstance(call.get(field), str):
        return call
    target = call[field]
    if target in {"query", "act"}:
        return call

    raw_args = copy.deepcopy(call["arguments"])
    if target in {"operations_wait", "operations_get", "operations_cancel", "operations_trace"}:
        suffix = target.removeprefix("operations_")
        op_id = raw_args.pop("operation_id", None)
        ids = [op_id] if isinstance(op_id, str) and op_id else []
        utool, uact = ("act", "cancel") if suffix == "cancel" else ("query", "job")
        return {
            **call,
            field: utool,
            "arguments": _pack_unified_arguments(utool, uact, suffix, {"ids": ids, **raw_args}),
        }

    nested_opts = raw_args.pop("options", None)
    if isinstance(nested_opts, dict):
        for k, val in nested_opts.items():
            raw_args.setdefault(k, val)
    op = raw_args.pop("operation", None)
    if "operation_ids" in raw_args:
        raw_args["ids"] = list(raw_args.pop("operation_ids") or [])

    if target in {"workspace", "project_query"} and op == "open" and raw_args.pop("capture_baseline", False):
        return {
            **call,
            field: "act",
            "arguments": _pack_unified_arguments("act", "baseline", "open", raw_args),
        }

    candidates: list[tuple[str, str | None]] = [(target, op)]
    if target == "process":
        candidates.append(("task_query", op))
    elif target == "workspace":
        candidates.append(("project_query", op))
    for (t_tool, t_op), leaf in _LEAF_TOOLS.items():
        if leaf == target:
            candidates.append((t_tool, t_op))
            break

    for pair in candidates:
        if pair in _REVERSE_UNIFIED:
            utool, uact, uview = _REVERSE_UNIFIED[pair]
            return {
                **call,
                field: utool,
                "arguments": _pack_unified_arguments(utool, uact, uview, raw_args),
            }
    return call


def rewrite_unified_receipt(rendered: dict[str, Any]) -> dict[str, Any]:
    """Rewrite legacy follow-up `next` / `next_call` hints into unified `query`/`act` form."""
    import json

    def _patch(obj: Any) -> None:
        if isinstance(obj, list):
            for elem in obj:
                _patch(elem)
            return
        if not isinstance(obj, dict):
            return
        nxt = obj.get("next")
        if isinstance(nxt, str) and nxt in _STRING_NEXT_MAP:
            obj["next"] = _STRING_NEXT_MAP[nxt]
        for key in ("next", "next_call"):
            val = obj.get(key)
            if isinstance(val, dict):
                obj[key] = _to_unified_call(val)
        for child_key in ("operations", "error"):
            if child_key in obj:
                _patch(obj[child_key])
        res = obj.get("result")
        if isinstance(res, dict):
            _patch(res)
            if isinstance(res.get("data"), dict):
                _patch(res["data"])

    structured = rendered.get("structuredContent")
    if isinstance(structured, dict):
        _patch(structured)
        content = rendered.get("content")
        if (
            isinstance(content, list)
            and content
            and isinstance(content[0], dict)
            and content[0].get("type") == "text"
        ):
            content[0]["text"] = json.dumps(structured, ensure_ascii=False)
    return rendered


async def invoke_unified(runtime, name: str, raw: dict[str, Any], principal) -> tuple[dict, str, dict]:
    """Translate `query` or `act` into the underlying v2.1 tool and optionally wait on pending ops."""
    plan: UnifiedPlan = translate(name, raw)
    if plan.help_for is not None:
        help_payload = await runtime.store.run(
            unified_help, runtime.store, principal, plan.help_for
        )
        return help_payload, "project_query", {"operation": "help"}
    if plan.local is not None:
        return plan.local, plan.tool, plan.args

    started = time.monotonic()
    value = await runtime.invoke(plan.tool, plan.args, principal)
    if (
        plan.wait > 0
        and isinstance(value, dict)
        and value.get("pending")
        and isinstance(value.get("operation_id"), str)
    ):
        op_id = value["operation_id"]
        latest = value
        while latest.get("pending"):
            remaining = plan.wait - (time.monotonic() - started)
            if remaining <= 0:
                break
            step_wait = min(10, max(1, math.ceil(remaining)))
            await runtime.wait_operation(op_id, principal, step_wait)
            latest = await runtime.store.run(
                runtime.operation,
                op_id,
                principal,
                {"include_output": True, "include_result": True, "output_limit": 8000},
            )
        if not latest.get("pending") and isinstance(latest.get("result"), dict):
            unwrapped = await runtime.store.run(
                runtime.authorized_result, op_id, latest["result"], principal
            )
            return unwrapped, plan.tool, plan.args
        return latest, plan.tool, plan.args
    return value, plan.tool, plan.args
