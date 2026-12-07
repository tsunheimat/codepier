"""Execution and schema-slimming adapter for unified `query`/`act` MCP calls."""

from __future__ import annotations

import copy
import math
import time
from typing import Any

from shared.unified_contracts import UnifiedPlan, compact_unified_definitions, translate
from shared.workspace_contracts import WORKSPACE_SCOPE


def strip_schema_prose(node: Any) -> Any:
    """Remove verbose prose descriptions/titles/defaults while keeping validation constraints."""
    if isinstance(node, list):
        return [strip_schema_prose(item) for item in node]
    if not isinstance(node, dict):
        return node
    out = {}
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
            if len(entry.get("description", "")) > 220:
                entry["description"] = entry["description"][:217].rstrip() + "..."
        slimmed.append(entry)
    return slimmed


def catalog_definitions(base_native: list[dict[str, Any]], catalog: str = "default") -> list[dict[str, Any]]:
    if catalog not in {"unified", "compact"}:
        return base_native
    unified = compact_unified_definitions(WORKSPACE_SCOPE)
    profile_tools = [copy.deepcopy(t) for t in base_native if t["name"] == "get_profile"]
    return [*unified, *profile_tools]


async def invoke_unified(runtime, name: str, raw: dict[str, Any], principal) -> tuple[dict, str, dict]:
    """Translate `query` or `act` into the underlying v2.1 tool and optionally wait on pending ops."""
    plan: UnifiedPlan = translate(name, raw)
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
        remaining = max(0.0, plan.wait - (time.monotonic() - started))
        if remaining > 0:
            op_id = value["operation_id"]
            wait_sec = min(10, max(1, math.ceil(remaining)))
            polled = await runtime.invoke(
                "task_query",
                {"operation": "wait", "operation_ids": [op_id], "wait_seconds": wait_sec},
                principal,
            )
            return polled, "task_query", {"operation": "wait", "operation_ids": [op_id]}
    return value, plan.tool, plan.args
