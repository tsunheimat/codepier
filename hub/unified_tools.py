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
    ("act", "exec"): (
        "Run one-shot execution: supply command for shell (or whole-VPS SSH with target='vps:<id>'), "
        "args={action:'git', argv:['git',...]} for Git, or args={action:'test', task:'<name>'|argv:[...]} "
        "for configured/explicit tests preserving RCH hooks."
    ),
    ("act", "session"): (
        "Operate persistent shells or interactive PTYs on the original local or saved VPS target "
        "(views: open, exec, read, write, resize, signal, status, close)."
    ),
    ("act", "vps_tmux_probe"): "Probe verified tmux availability and version on an authorized saved VPS over Runner OpenSSH.",
    ("act", "vps_stage"): "Stage an immutable registered artifact to an authorized VPS over Runner OpenSSH batch SFTP with SHA-256 readback verification.",
    ("act", "cancel"): "Request cooperative cancellation for operation IDs (ids=[...]) or incremental searches (view='search').",
    ("act", "rch_job"): "Observe, recover, or cancel an original RCH test job (args.original_operation_id) without replaying the test.",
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


def apply_schema_mode(definitions: list[dict[str, Any]], schemas: str = "full") -> list[dict[str, Any]]:
    if schemas == "full":
        return definitions
    slimmed = []
    for item in definitions:
        entry = copy.deepcopy(item)
        if schemas in {"lean", "none"}:
            if entry["name"] != "get_profile":
                entry.pop("outputSchema", None)
            entry["inputSchema"] = strip_schema_prose(entry["inputSchema"])
            if len(entry.get("description", "")) > 240:
                entry["description"] = entry["description"][:237].rstrip() + "..."
        slimmed.append(entry)
    return slimmed


@iam.read_decision
def connection_capabilities(store, principal) -> dict[str, bool]:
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
    }


def visible_directory(store=None, principal=None) -> dict[str, dict[str, list[str]]]:
    if store is None or principal is None:
        return {
            tool: {act: list(views) for act, views in acts.items()}
            for tool, acts in UNIFIED_ACTIONS.items()
        }
    caps = connection_capabilities(store, principal)
    visible: dict[str, dict[str, list[str]]] = {"query": {}, "act": {}}
    if not caps["read"]:
        return visible

    for act, views in UNIFIED_ACTIONS["query"].items():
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
            "search",
            "skills",
            "tasks",
            "worktrees",
        } and not caps["project_read"]:
            continue
        if act == "project" and not caps["project_read"]:
            visible["query"][act] = ["list", "dashboard"]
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
            "lsp",
        } and not caps["project_write"]:
            continue
        if act in {"worktree", "rch_job", "validate"} and not caps["project_execute"]:
            continue
        if act in {"exec", "session", "cancel"} and not caps["execute_any"]:
            continue
        if act in {"vps_tmux_probe", "vps_stage"} and not caps["vps"]:
            continue
        if act == "project_create" and not caps["project_create"]:
            continue
        if act == "gui" and not caps["computer"]:
            continue
        visible["act"][act] = list(views)

    return visible


def catalog_definitions(
    base_native: list[dict[str, Any]],
    catalog: str = "default",
    *,
    store=None,
    principal=None,
) -> list[dict[str, Any]]:
    if catalog not in {"unified", "compact"}:
        return base_native
    visible = visible_directory(store, principal)
    unified = compact_unified_definitions(WORKSPACE_SCOPE, visible=visible)
    profile_tools = [copy.deepcopy(t) for t in base_native if t["name"] == "get_profile"]
    return [*unified, *profile_tools]


def unified_instructions(store, principal) -> str:
    visible = visible_directory(store, principal)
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
            "args={action:'test', task:'<name>'} or args={action:'test', argv:[...]} for tests. "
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
    parts.append("Use query(action='help', args={tool, action, view, detail}) for parameters and schemas.")
    return " ".join(parts)


def unified_help(store, principal, help_for: dict[str, Any]) -> dict[str, Any]:
    from shared.contracts import TOOLS, _compact_input_schema
    from shared.core_contracts import CORE_ACTIONS
    from shared.unified_contracts import _LEAF_TOOLS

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
            schema = _compact_input_schema(TOOLS[backend].model.model_json_schema())
            schema.get("properties", {}).pop("operation", None)
            if "operation" in schema.get("required", []):
                schema["required"] = [r for r in schema["required"] if r != "operation"]
            entry["argsSchema"] = schema
        views_out[v] = entry

    return {
        "tool": chosen_tool,
        "action": req_action,
        "guide": _GUIDES.get((chosen_tool, req_action), ""),
        "views": views_out,
    }


def _to_unified_job_call(call: Any) -> Any:
    if not isinstance(call, dict) or not isinstance(call.get("arguments"), dict):
        return call
    field = "name" if "name" in call else "tool"
    target = call.get(field)
    raw_args = dict(call["arguments"])
    if target in {"operations_wait", "operations_get"}:
        view = "wait" if target == "operations_wait" else "get"
        op_id = raw_args.pop("operation_id", None)
        ids = [op_id] if isinstance(op_id, str) and op_id else []
        return {
            **call,
            field: "query",
            "arguments": {
                "action": "job",
                "view": view,
                "ids": ids,
                **({"args": raw_args} if raw_args else {}),
            },
        }
    if target in {"task_query", "process"} and raw_args.get("operation") in {"wait", "get"}:
        view = raw_args.pop("operation")
        ids = list(raw_args.pop("operation_ids", []))
        nested_opts = dict(raw_args.pop("options", {}))
        merged_args = {**raw_args, **nested_opts}
        return {
            **call,
            field: "query",
            "arguments": {
                "action": "job",
                "view": view,
                "ids": ids,
                **({"args": merged_args} if merged_args else {}),
            },
        }
    return call


def rewrite_unified_receipt(rendered: dict[str, Any]) -> dict[str, Any]:
    """Rewrite legacy follow-up `next` / `next_call` hints into unified `query(action='job')` form."""
    import json

    def _patch(obj: Any) -> None:
        if not isinstance(obj, dict):
            return
        if obj.get("next") in {"task_query", "operations_wait", "operations_get"}:
            obj["next"] = "query"
        for key in ("next", "next_call"):
            if isinstance(obj.get(key), dict):
                obj[key] = _to_unified_job_call(obj[key])
        if isinstance(obj.get("operations"), list):
            for item in obj["operations"]:
                _patch(item)
        if isinstance(obj.get("result"), dict) and isinstance(obj["result"].get("data"), dict):
            _patch(obj["result"]["data"])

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
