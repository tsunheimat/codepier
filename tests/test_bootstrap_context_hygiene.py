"""Regression tests for split-pool bootstrap context accuracy and context-window hygiene."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import uuid

from jsonschema import Draft202012Validator
import pytest

import agent.git_freshness as git_freshness
from shared.contracts import tool_definitions
from tests.routing_support import routing_stack  # noqa: F401


def _schema(name: str) -> dict:
    return next(item["outputSchema"] for item in tool_definitions() if item["name"] == name)


def _mcp_open(r, *, token: str | None = None, context_id: str = "") -> dict:
    args = {"operation": "open", "project": r.project["alias"]}
    if context_id:
        args["context_id"] = context_id
    resp = r.s.mcp("project_query", args, token_value=token)
    assert not resp.get("isError"), resp
    data = resp["structuredContent"]
    if data.get("pending"):
        polled = r.s.mcp(
            "task_query",
            {"operation": "wait", "operation_ids": [data["operation_id"]], "wait_seconds": 10},
            token_value=token,
        )
        op = polled["structuredContent"]["operations"][0]
        assert op["state"] == "succeeded", op
        data = {"operation_id": op["id"], **op["result"]["data"]}
    Draft202012Validator(_schema("project_query")).validate(data)
    return data


def test_pure_python_git_freshness_fallback_when_git_cli_is_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, stdout=subprocess.DEVNULL)
    expected_head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    subprocess.run(["git", "-C", str(repo), "config", "branch.main.remote", "origin"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "branch.main.merge", "refs/heads/main"], check=True)
    (repo / ".git" / "FETCH_HEAD").write_text(expected_head + "\t\tbranch 'main' of origin\n", encoding="utf-8")

    # Also test packed-refs resolution and linked worktree `.git` pointer files.
    subprocess.run(["git", "-C", str(repo), "pack-refs", "--all"], check=True)
    wt = tmp_path / "worktree-checkout"
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "-b", "feature/clean-context", str(wt)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    def missing_git(*_args, **_kwargs):
        raise FileNotFoundError(2, "No such file or directory: 'git'")

    monkeypatch.setattr(subprocess, "run", missing_git)

    fresh = git_freshness.freshness(repo)
    assert fresh["available"] is True
    assert fresh["branch"] == "main"
    assert fresh["head"] == expected_head
    assert fresh["upstream"] == "origin/main"
    assert fresh["dirty"] is None
    assert fresh["status_reason"] == "git_cli_unavailable"
    assert isinstance(fresh["last_fetch_age_seconds"], int)

    wt_fresh = git_freshness.freshness(wt)
    assert wt_fresh["available"] is True
    assert wt_fresh["branch"] == "feature/clean-context"
    assert wt_fresh["head"] == expected_head


@pytest.mark.integration
def test_split_storage_pool_open_reports_shell_runner_and_eliminates_context_pollution(routing_stack):
    from shared.util import atomic_json
    from tests.support import wait_for

    r = routing_stack
    # Configure a wildcard task on the external Runner (including a private env var that must never leak)
    # and add a long README so document preview is truncated and emits a public `next` hint.
    r.s.stop_agent()
    r.s.config.setdefault("tasks", {})["routed_smoke"] = {
        "command": ["echo", "ok"],
        "projects": ["*"],
        "timeout": 15,
        "description": "Split-pool smoke task",
        "env": {"SUPER_SECRET_TOKEN": "must-never-appear-in-bootstrap"},
    }
    atomic_json(r.s.config_path, r.s.config)
    r.s.start_agent()

    (r.s.imago / "README.md").write_text("# Imago\n" + ("line of documentation\n" * 300), encoding="utf-8")

    rw_profile = r.s.create_profile(
        {"project_rules": [{"projects": [r.project["id"]], "actions": ["read", "write", "execute"]}]}
    )
    rw_conn = r.s.create_connection(rw_profile)
    rw_token = rw_conn["token"]

    listed = r.s.mcp("project_query", {"operation": "list"}, token_value=rw_token)["structuredContent"]["projects"]
    listed_proj = next(p for p in listed if p["id"] == r.project["id"])
    assert listed_proj["allow_tasks"] is True
    assert listed_proj["shell_enabled"] is True
    assert listed_proj["online"] is True
    assert listed_proj["shell_online"] is True

    opened = _mcp_open(r, token=rw_token)
    # File bootstrap ran on the built-in Hub agent, yet execution & allow_tasks reflect the external shell Runner!
    assert opened["route"]["family"] == "files"
    assert opened["route"]["device_id"] == r.builtin
    assert opened["workspace"]["allow_tasks"] is True

    exec_block = opened["context"]["execution"]
    assert exec_block["shell"]["enabled"] is True
    assert exec_block["shell"]["effective_ready"] is True
    assert exec_block["shell"]["caller_permitted"] is True
    assert exec_block["shell"]["denial"] is None
    assert exec_block["shell"]["next"] == "exec"
    assert isinstance(exec_block.get("tools"), dict) and "python3" in exec_block["tools"]

    # Configured task metadata from the external Runner is surfaced without leaking secrets or retired tool names.
    tasks_block = opened["context"]["tasks"]
    assert tasks_block["enabled"] is True
    assert tasks_block["next"] == "project_query"
    assert any(t["name"] == "routed_smoke" for t in tasks_block["items"])
    assert "must-never-appear-in-bootstrap" not in json.dumps(opened)
    assert "SUPER_SECRET_TOKEN" not in json.dumps(opened)

    # Truncated document hints use active public tool `read`, never retired `fs_read`.
    readme_doc = next(d for d in opened["context"]["documents"] if d["path"] == "README.md")
    assert readme_doc["truncated"] is True
    assert readme_doc["next"] == "read"

    # Deduplicated payload: `project_vps` appears once at top-level, never duplicated inside `context.execution`,
    # and static boilerplate keys are stripped from `open_workspace`.
    assert "project_vps" in opened
    assert "project_vps" not in exec_block
    for boilerplate_key in ("context_scope", "next"):
        assert boilerplate_key not in opened
    for ctx_boilerplate in ("trust", "next"):
        assert ctx_boilerplate not in opened["context"]
    for exec_boilerplate in ("note", "execution_policy"):
        assert exec_boilerplate not in exec_block
    assert "filesystem_scope" not in exec_block["shell"]
    serialized = json.dumps(opened)
    for retired in ('"fs_read"', '"shell_exec"', '"tasks_list"'):
        assert retired not in serialized

    # Compact 2-tool (`query` / `act`) connections rewrite nested bootstrap `next` hints to `query` / `act`.
    compact_profile = r.s.must(
        r.s.client.post(
            f"/api/spaces/{r.s.space_id}/profiles",
            json={
                "label": "Compact Split-Pool Profile",
                "builtin_tools": "compact",
                "tool_descriptions": "short",
                "policy": {
                    "project_rules": [{"projects": [r.project["id"]], "actions": ["read", "write", "execute"]}]
                },
                "idempotency_key": uuid.uuid4().hex,
            },
        )
    )
    compact_conn = r.s.create_connection(compact_profile)
    compact_resp = r.s.mcp("query", {"action": "project", "project": r.project["alias"]}, token_value=compact_conn["token"])
    assert not compact_resp.get("isError"), compact_resp
    compact_open = compact_resp["structuredContent"]
    assert compact_open["context"]["execution"]["shell"]["enabled"] is True
    assert compact_open["context"]["execution"]["shell"]["next"] == "act"
    assert compact_open["context"]["tasks"]["next"] == "query"
    compact_readme = next(d for d in compact_open["context"]["documents"] if d["path"] == "README.md")
    assert compact_readme["next"] == "query"

    # Read-only Profile connection sees `caller_permitted: False`, `INSUFFICIENT_SCOPE`, and collapsed disabled block
    # (both in `open_workspace` on the files node and in `status` on the external shell Runner).
    ro_profile = r.s.create_profile({"project_rules": [{"projects": [r.project["id"]], "actions": ["read"]}]})
    ro_conn = r.s.create_connection(ro_profile)
    ro_open = _mcp_open(r, token=ro_conn["token"])
    ro_shell = ro_open["context"]["execution"]["shell"]
    assert ro_shell["enabled"] is False
    assert ro_shell["caller_permitted"] is False
    assert ro_shell["effective_ready"] is False
    assert ro_shell["denial"]["code"] == "INSUFFICIENT_SCOPE"
    assert "tools" not in ro_open["context"]["execution"]
    assert "ssh" not in ro_open["context"]["execution"]
    assert ro_open["context"]["tasks"] == {"enabled": False, "items": []}

    ro_status_resp = r.s.mcp("project_query", {"operation": "status", "project": r.project["alias"]}, token_value=ro_conn["token"])
    assert not ro_status_resp.get("isError"), ro_status_resp
    ro_status = ro_status_resp["structuredContent"]
    if ro_status.get("pending"):
        polled = r.s.mcp("task_query", {"operation": "wait", "operation_ids": [ro_status["operation_id"]], "wait_seconds": 10}, token_value=ro_conn["token"])
        ro_status = {"operation_id": ro_status["operation_id"], **polled["structuredContent"]["operations"][0]["result"]["data"]}
    assert ro_status["shell"]["enabled"] is False
    assert ro_status["shell"]["caller_permitted"] is False
    assert ro_status["shell"]["denial"]["code"] == "INSUFFICIENT_SCOPE"

    # Stopping the external shell Runner does NOT block `open_workspace` on the built-in files device,
    # invalidates the previous `context_id`, and truthfully reports `DEVICE_OFFLINE` + `shell_online: False`.
    r.s.stop_agent()
    wait_for(
        lambda: not any(
            d["id"] == r.s.device and d["online"]
            for d in r.s.client.get("/api/devices").json().get("devices", [])
        ),
        timeout=16,
    )
    offline_list = r.s.mcp("project_query", {"operation": "list"}, token_value=rw_token)["structuredContent"]["projects"]
    offline_proj = next(p for p in offline_list if p["id"] == r.project["id"])
    assert offline_proj["online"] is True
    assert offline_proj["shell_online"] is False

    offline_open = _mcp_open(r, token=rw_token, context_id=opened["context_id"])
    assert offline_open["context_unchanged"] is False
    assert offline_open["context"]["execution"]["shell"]["enabled"] is False
    assert offline_open["context"]["execution"]["shell"]["denial"]["code"] == "DEVICE_OFFLINE"
