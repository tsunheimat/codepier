"""A bounded, read-only bootstrap index. No project commands are executed."""
from __future__ import annotations

import stat
import time
from pathlib import PurePosixPath

from agent import git_freshness
from agent.shell import execution_info
from shared.mcp_presentation import compact_bootstrap_execution
from shared.util import DevError

DOCUMENTS = ("AGENTS.md", "CLAUDE.md", "README.md", "README.rst", "README.txt", "pyproject.toml", "package.json",
             "go.mod", "Cargo.toml", "Makefile", "Dockerfile", "requirements.txt", "CONTRIBUTING.md")


def project_context(engine, project, args):
    root, spec = engine.root(project)
    deadline = time.monotonic() + 4
    documents, remaining, warnings, tree = [], [], [], []
    used, truncated = 0, False

    def preview(relative):
        nonlocal used, truncated
        try:
            path = engine.path(root, relative, False)
            if not path.exists():
                return
            if len(documents) >= args["max_files"] or used >= args["max_chars"] or time.monotonic() > deadline:
                remaining.append(relative)
                truncated = True
                return
            item = engine.read(project, {"path": relative, "max_lines": 80})
            limit = min(2400, args["max_chars"] - used)
            original = item["content"]
            item["content"] = original[:limit]
            used += len(item["content"])
            if len(original) > limit:
                item["truncated"] = True
                # Re-read the partially shown line instead of silently skipping it.
                item["next_start_line"] = item["content"].count("\n") + 1
                item["end_line"] = item["next_start_line"]
            item["next"] = "fs_read" if item["truncated"] else None
            documents.append(item)
            truncated = truncated or item["truncated"]
        except (DevError, OSError) as exc:
            warnings.append({"path": relative, "code": getattr(exc, "code", "READ_FAILED")})
            truncated = True

    # Prefer known entry documents before spending the scan budget on directories.
    for relative in DOCUMENTS:
        preview(relative)
    try:
        for path, relative, st in engine.walk(root, root, depth=1, deadline=deadline):
            if len(tree) >= 120:
                truncated = True
                break
            tree.append({"path": relative, "type": "directory" if stat.S_ISDIR(st.st_mode) else "file"})
    except (DevError, OSError) as exc:
        warnings.append({"path": ".", "code": getattr(exc, "code", "SCAN_FAILED")})
        truncated = True

    for directory in ("docs",):
        try:
            start = engine.path(root, directory)
            if not start.exists():
                continue
            if not start.is_dir():
                warnings.append({"path": directory, "code": "NOT_DIRECTORY"})
                truncated = True
                continue
            count = 0
            for path, relative, st in engine.walk(root, start, depth=1, deadline=deadline):
                count += 1
                if count > 200:
                    truncated = True
                    break
                if not stat.S_ISREG(st.st_mode):
                    continue
                if path.suffix.lower() in {".md", ".rst", ".txt"}:
                    if len(documents) + len(remaining) >= 64:
                        truncated = True
                        break
                    preview(relative)
        except (DevError, OSError) as exc:
            warnings.append({"path": directory, "code": getattr(exc, "code", "SCAN_FAILED")})
            truncated = True

    bootstrap = project.get("_bootstrap_execution")
    if isinstance(bootstrap, dict) and isinstance(bootstrap.get("execution"), dict) and isinstance(bootstrap.get("tasks"), dict):
        tasks_block = bootstrap["tasks"]
        exec_block = bootstrap["execution"]
    else:
        scopes = project.get("_coding_scopes")
        caller_permitted = ("execute" in scopes) if isinstance(scopes, list) else True
        allowed_tasks = []
        enabled = bool(project.get("allow_tasks") and spec.get("allow_tasks") and caller_permitted)
        if enabled:
            for name, task in engine.config.get("tasks", {}).items():
                allowed = task.get("projects", [])
                if "*" in allowed or project.get("alias") in allowed or project.get("id") in allowed:
                    if len(allowed_tasks) == 32:
                        truncated = True
                        break
                    allowed_tasks.append({"name": name, "description": task.get("description", "")[:300]})
        tasks_block = {"enabled": enabled, "items": allowed_tasks, **({"next": "tasks_list"} if enabled else {})}
        exec_block = compact_bootstrap_execution(execution_info(engine.config, project, spec, root))
    return {"project": project.get("alias"), "project_root": str(root), "documents": documents,
            "root_entries": tree, "tasks": tasks_block,
            "execution": exec_block,
            "git_freshness": git_freshness.freshness(root),
            "truncated": truncated, "remaining_documents": remaining, "warnings": warnings,
            "budget": {"preview_chars": used, "max_chars": args["max_chars"], "max_files": args["max_files"]},
            "scope": "Known root documents and first-level docs only. NOT a full repository scan."}
