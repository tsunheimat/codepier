"""Two compact public tools (`query` and `act`) over CodePier v2.1 Workspace facades.

Every unified call translates into exactly one existing v2.1 tool invocation, so
two-stage Space + AccessProfile permissions, idempotency, receipts and Runner
routing remain 100% single-path and cannot be bypassed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import Field

from shared.coding_contracts import CodingArgs
from shared.integration_contracts import NativeFile
from shared.util import DevError

UNIFIED_TOOLS = frozenset({"query", "act"})
MAX_WAIT_SECONDS = 60

UNIFIED_ACTIONS: dict[str, dict[str, dict[str, tuple[str, str | None]]]] = {
    "query": {
        "project": {
            "open": ("project_query", "open"),
            "list": ("project_query", "list"),
            "resolve": ("workspace", "resolve"),
            "context": ("workspace", "context"),
            "dashboard": ("project_query", "dashboard"),
            "status": ("project_query", "status"),
            "readiness": ("project_query", "readiness"),
            "routes": ("project_query", "routes"),
            "tests": ("project_query", "tests"),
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
            "cancel": ("process", "search_cancel"),
        },
        "job": {
            "get": ("task_query", "get"),
            "wait": ("task_query", "wait"),
            "list": ("task_query", "list"),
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
        "targets": {
            "list": ("vps", None),
            "tmux": ("vps_tmux_probe", None),
        },
        "session": {
            "status": ("session", "status"),
            "read": ("session", "read"),
        },
        "conversations": {
            "list": ("conversations", "list"),
            "get": ("conversations", "get"),
        },
        "whoami": {
            "access": ("get_access_context", None),
            "profile": ("get_profile", None),
        },
        "gui": {
            "status": ("browser", "status"),
            "snapshot": ("browser", "snapshot"),
            "app_status": ("computer", "status"),
            "apps": ("computer", "apps"),
            "observe": ("computer", "observe"),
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
            "write": ("session", "write"),
            "resize": ("session", "resize"),
            "signal": ("session", "signal"),
            "close": ("session", "close"),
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
        "vps_stage": {
            "stage": ("vps_artifact_stage", None),
        },
        "knowledge": {
            "build": ("project_knowledge_build", None),
        },
        "baseline": {
            "open": ("workspace", "open"),
        },
        "cancel": {
            "cancel": ("process", "cancel"),
            "rch_job": ("process", "rch_job"),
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
        "gui": {
            "open": ("browser", "open"),
            "action": ("browser", "action"),
            "close": ("browser", "close"),
            "app_open": ("computer", "open"),
            "app_action": ("computer", "action"),
            "app_close": ("computer", "close"),
        },
    },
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
    target: str = Field(default="", max_length=100)
    wait: int = Field(default=0, ge=0, le=MAX_WAIT_SECONDS)
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=128)
    args: dict[str, Any] = Field(default_factory=dict)


class UnifiedAct(CodingArgs):
    action: str = Field(min_length=1, max_length=64)
    view: str = Field(default="", max_length=64)
    project: str = Field(default="", max_length=100)
    workspace_id: str = Field(default="", pattern=r"^(|[a-f0-9]{32})$")
    path: str = Field(default="", max_length=1024)
    offset: int | None = Field(default=None, ge=0, le=1048576)
    limit: int | None = Field(default=None, ge=1, le=2000)
    expected_sha256: str = Field(default="", pattern=r"^(|new|[a-f0-9]{64})$")
    content: str | None = Field(default=None, max_length=1048576)
    edits: list[dict[str, Any]] = Field(default_factory=list, max_length=20)
    command: str = Field(default="", max_length=65536)
    cwd: str = Field(default="", max_length=4096)
    target: str = Field(default="", max_length=100)
    timeout_seconds: int | None = Field(default=None, ge=1, le=86400)
    ids: list[str] = Field(default_factory=list, max_length=16)
    file: NativeFile | None = None
    wait: int = Field(default=10, ge=0, le=MAX_WAIT_SECONDS)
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


def translate(name: str, raw: dict[str, Any]) -> UnifiedPlan:
    from shared.contracts import TOOLS
    from shared.core_contracts import CORE_ACTIONS

    model = (UnifiedQuery if name == "query" else UnifiedAct).model_validate(raw)
    action_map = UNIFIED_ACTIONS[name].get(model.action)
    if not action_map:
        raise DevError(
            "UNKNOWN_ACTION",
            f"Unknown {name} action {model.action!r}; call query(action='help') to inspect actions.",
            400,
        )
    chosen_view = model.view
    if not chosen_view:
        if isinstance(model, UnifiedAct) and model.action == "edit" and model.content is not None and not model.edits:
            chosen_view = "write"
        elif name == "query" and model.action == "file" and (
            "paths" in model.args or "items" in model.args
        ):
            chosen_view = "batch"
        else:
            chosen_view = next(iter(action_map))
    if chosen_view not in action_map:
        raise DevError(
            "UNKNOWN_VIEW",
            f"Unknown view {chosen_view!r} for {name}.{model.action}; valid views: {', '.join(action_map)}",
            400,
        )

    if name == "query" and model.action == "help" and not model.args.get("tool"):
        summary = {
            t: {act: list(views) for act, views in acts.items()}
            for t, acts in UNIFIED_ACTIONS.items()
        }
        return UnifiedPlan(name, model.action, chosen_view, "project_query", {}, local={"catalog": summary})

    target_tool, target_op = action_map[chosen_view]
    extra = dict(model.args)
    payload: dict[str, Any] = {}

    if target_op is not None:
        payload["operation"] = target_op
    if model.project:
        payload["project"] = model.project
    if model.workspace_id:
        payload["workspace_id"] = model.workspace_id
    if model.idempotency_key:
        payload["idempotency_key"] = model.idempotency_key

    # Map common top-level shortcuts cleanly onto target contract fields or options.
    advanced_backend = CORE_ACTIONS.get(
        "workspace" if target_tool == "project_query" else "process" if target_tool == "task_query" else target_tool,
        {},
    ).get(target_op or "")

    if advanced_backend:
        options = dict(extra.pop("options", {}))
        options.update(extra)
        if model.path and "path" not in options:
            options["path"] = model.path
        if model.offset is not None and "offset" not in options:
            options["offset"] = model.offset
        if model.limit is not None and "limit" not in options:
            options["limit"] = model.limit
        if name == "act":
            assert isinstance(model, UnifiedAct)
            if model.file is not None:
                payload["file"] = model.file
            if model.command and "command" not in options:
                options["command"] = model.command
        payload["options"] = options
    else:
        target_fields = set(TOOLS[target_tool].model.model_fields) if target_tool in TOOLS else set()
        if model.path and "path" in target_fields:
            payload["path"] = model.path
        if model.offset is not None and "offset" in target_fields:
            payload["offset"] = model.offset
        if model.limit is not None and "limit" in target_fields:
            payload["limit"] = model.limit
        if model.ids and "operation_ids" in target_fields:
            payload["operation_ids"] = list(model.ids)
        if model.target and "target" in target_fields:
            payload["target"] = model.target
        if name == "act":
            assert isinstance(model, UnifiedAct)
            if model.expected_sha256 and "expected_sha256" in target_fields:
                payload["expected_sha256"] = model.expected_sha256
            if model.content is not None and "content" in target_fields:
                payload["content"] = model.content
            if model.edits and "edits" in target_fields:
                payload["edits"] = model.edits
            if model.command and "command" in target_fields:
                payload["command"] = model.command
            if model.cwd and "cwd" in target_fields:
                payload["cwd"] = model.cwd
            if model.timeout_seconds is not None and "timeout_seconds" in target_fields:
                payload["timeout_seconds"] = model.timeout_seconds
            if model.action == "baseline" and chosen_view == "open":
                payload["capture_baseline"] = True
        for key, value in extra.items():
            if not target_fields or key in target_fields:
                payload[key] = value
            elif "options" in target_fields:
                payload.setdefault("options", {})[key] = value
            else:
                payload[key] = value

    return UnifiedPlan(name, model.action, chosen_view, target_tool, payload, wait=model.wait)


def compact_unified_definitions(workspace_scope: str) -> list[dict[str, Any]]:
    """Build ultra-lean `query` + `act` tool definitions (-80%+ tokens vs full 18-tool catalog)."""
    schemes = [{"type": "oauth2", "scopes": [workspace_scope]}]
    str_s = {"type": "string"}
    int_s = {"type": "integer", "minimum": 0}
    query_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["action"],
        "properties": {
            "action": {"type": "string", "enum": sorted(UNIFIED_ACTIONS["query"])},
            "view": str_s,
            "project": str_s,
            "workspace_id": {"type": "string", "pattern": "^(|[a-f0-9]{32})$"},
            "path": str_s,
            "offset": int_s,
            "limit": {"type": "integer", "minimum": 1},
            "ids": {"type": "array", "items": str_s, "maxItems": 16},
            "target": str_s,
            "wait": {"type": "integer", "minimum": 0, "maximum": MAX_WAIT_SECONDS},
            "idempotency_key": str_s,
            "args": {"type": "object", "additionalProperties": True},
        },
    }
    act_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["action"],
        "properties": {
            "action": {"type": "string", "enum": sorted(UNIFIED_ACTIONS["act"])},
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
            "target": str_s,
            "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 86400},
            "ids": {"type": "array", "items": str_s, "maxItems": 16},
            "wait": {"type": "integer", "minimum": 0, "maximum": MAX_WAIT_SECONDS},
            "idempotency_key": {"type": "string", "minLength": 8, "maxLength": 128},
            "args": {"type": "object", "additionalProperties": True},
        },
    }
    return [
        {
            "name": "query",
            "description": (
                "Read authorized workspace/project data, files (single or batch), .gitignore-filtered trees, "
                "SHA-verified knowledge maps, operation logs (with args.output_offset), VPS targets and status. "
                "Use action='help' to inspect views and args."
            ),
            "inputSchema": query_schema,
            "annotations": {
                "readOnlyHint": True,
                "destructiveHint": False,
                "idempotentHint": True,
                "openWorldHint": False,
            },
            "securitySchemes": schemes,
            "_meta": {"securitySchemes": schemes, "codepier/authorizationMode": "workspace"},
        },
        {
            "name": "act",
            "description": (
                "Mutate authorized project files (SHA-checked edit/write), capture baselines, build knowledge maps, "
                "run one-shot commands or stateful sessions, stage verified artifacts to VPS over SFTP, or manage worktrees. "
                "Supply a unique idempotency_key per mutation; recover uncertain work via query(action='job')."
            ),
            "inputSchema": act_schema,
            "annotations": {
                "readOnlyHint": False,
                "destructiveHint": True,
                "idempotentHint": True,
                "openWorldHint": True,
            },
            "securitySchemes": schemes,
            "_meta": {"securitySchemes": schemes, "codepier/authorizationMode": "workspace"},
        },
    ]
