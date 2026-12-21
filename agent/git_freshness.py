"""Bounded local Git metadata only: no fetch, hooks, project code or writes."""

from __future__ import annotations

import configparser
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile
import time


_REF_TIMEOUT = 3
_OPEN_STATUS_TIMEOUT = 3
_CHANGES_TIMEOUT = 10


def _read(root, args, *, trim=True, timeout=_REF_TIMEOUT):
    with tempfile.TemporaryFile() as output:
        result = subprocess.run(
            [
                "git",
                "-c",
                "safe.directory=*",
                "-c",
                "core.fsmonitor=false",
                "-c",
                "core.hooksPath=" + os.devnull,
                "-c",
                "core.untrackedCache=false",
                "--no-optional-locks",
                *args,
            ],
            cwd=root,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
            env={
                **{
                    key: value
                    for key, value in os.environ.items()
                    if not key.upper().startswith("GIT_")
                },
                "GIT_OPTIONAL_LOCKS": "0",
                "GIT_NO_LAZY_FETCH": "1",
                "GIT_TERMINAL_PROMPT": "0",
            },
        )
        if result.returncode:
            raise ValueError("git metadata unavailable")
        output.seek(0)
        data = output.read(1024 * 1024 + 1)
        if len(data) > 1024 * 1024:
            raise ValueError("git metadata exceeds budget")
        decoded = data.decode("utf-8", "replace")
        return decoded.strip() if trim else decoded


def _unavailable(reason):
    return {"available": False, "reason": reason, "network_checked": False}


_HEX_OID = re.compile(r"^[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?$")


def _safe_small_text(path: Path, max_bytes: int = 4096) -> str | None:
    try:
        if path.is_symlink() or not path.is_file():
            return None
        size = path.stat().st_size
        if size > max_bytes:
            return None
        return path.read_bytes().decode("utf-8", "replace").strip()
    except OSError:
        return None


def _resolve_ref_oid(git_dir: Path, common_dir: Path, ref: str) -> str | None:
    parts = PurePosixPath(ref).parts
    if not parts or parts[0] != "refs" or ".." in parts or any(p.startswith(".") for p in parts):
        return None
    for base in (git_dir, common_dir):
        value = _safe_small_text(base.joinpath(*parts), 256)
        if value and _HEX_OID.match(value):
            return value.lower()
    packed = _safe_small_text(common_dir / "packed-refs", 4 * 1024 * 1024)
    if packed:
        suffix = " " + ref
        for line in packed.splitlines():
            if not line or line.startswith(("#", "^")):
                continue
            if line.endswith(suffix):
                oid = line[: -len(suffix)].strip()
                if _HEX_OID.match(oid):
                    return oid.lower()
    return None


def _pure_python_freshness(root: Path) -> dict[str, object] | None:
    """Read local `.git` metadata without a `git` binary (e.g. slim Hub file container)."""
    marker = root / ".git"
    if not marker.exists() or marker.is_symlink():
        return None
    if marker.is_dir():
        git_dir = common_dir = marker
    else:
        pointer = _safe_small_text(marker, 4096)
        if not pointer or not pointer.startswith("gitdir:"):
            return None
        raw_target = pointer[len("gitdir:") :].strip()
        target = Path(raw_target)
        git_dir = target if target.is_absolute() else (root / target)
        if git_dir.is_symlink() or not git_dir.is_dir():
            return None
        common_raw = _safe_small_text(git_dir / "commondir", 4096)
        if common_raw:
            common_target = Path(common_raw)
            common_dir = common_target if common_target.is_absolute() else (git_dir / common_target)
            if common_dir.is_symlink() or not common_dir.is_dir():
                return None
        else:
            common_dir = git_dir

    head_raw = _safe_small_text(git_dir / "HEAD", 4096)
    if not head_raw:
        return None

    branch: str | None = None
    head_oid: str | None = None
    if head_raw.startswith("ref:"):
        ref = head_raw[4:].strip()
        if ref.startswith("refs/heads/"):
            branch = ref[len("refs/heads/") :]
        head_oid = _resolve_ref_oid(git_dir, common_dir, ref)
    elif _HEX_OID.match(head_raw):
        branch = "(detached)"
        head_oid = head_raw.lower()
    else:
        return None

    upstream: str | None = None
    cfg_text = _safe_small_text(common_dir / "config", 256 * 1024)
    if cfg_text and branch and branch != "(detached)":
        parser = configparser.RawConfigParser()
        try:
            parser.read_string(cfg_text)
            section = f'branch "{branch}"'
            if parser.has_section(section):
                remote = parser.get(section, "remote", fallback="").strip()
                merge = parser.get(section, "merge", fallback="").strip()
                if remote and merge.startswith("refs/heads/"):
                    upstream = f"{remote}/{merge[len('refs/heads/'):]}"
        except configparser.Error:
            pass

    last_fetch_age: int | None = None
    for candidate in (git_dir / "FETCH_HEAD", common_dir / "FETCH_HEAD"):
        try:
            if not candidate.is_symlink() and candidate.is_file():
                last_fetch_age = max(0, int(time.time() - candidate.stat().st_mtime))
                break
        except OSError:
            pass

    return {
        "available": True,
        "branch": branch,
        "upstream": upstream,
        "head": head_oid,
        "ahead": None,
        "behind": None,
        "dirty": None,
        "network_checked": False,
        "last_fetch_age_seconds": last_fetch_age,
        "status_reason": "git_cli_unavailable",
    }


def _root_error(root):
    marker = root / ".git"
    if not marker.exists() or marker.is_symlink():
        return "not_a_git_root"
    try:
        # Unlike status, this does not walk the index or working tree.
        if _read(root, ["rev-parse", "--is-inside-work-tree", "--show-prefix"]) != "true":
            return "not_a_git_root"
    except FileNotFoundError:
        return "git_cli_missing"
    except subprocess.TimeoutExpired:
        return "git_metadata_timeout"
    except (OSError, subprocess.SubprocessError, ValueError):
        return "git_metadata_unavailable"
    return None


def _try_ref(root, args):
    try:
        return _read(root, args) or None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def working_changes(root, *, offset, limit):
    root = Path(root)
    if reason := _root_error(root):
        return _unavailable(reason)
    try:
        status = _read(
            root,
            ["status", "--porcelain=v1", "--untracked-files=normal"],
            trim=False,
            timeout=_CHANGES_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return _unavailable("git_status_timeout")
    except (OSError, subprocess.SubprocessError, ValueError):
        return _unavailable("git_status_unavailable")
    entries = status.splitlines()
    end = offset + limit
    return {
        "available": True,
        "scope": "working_tree",
        "network_checked": False,
        "dirty": len(entries),
        "entries": entries[offset:end],
        "offset": offset,
        "next_offset": end if end < len(entries) else None,
    }


def _partial_freshness(root, result, reason, warning):
    result.update(
        dirty=None,
        upstream=None,
        ahead=None,
        behind=None,
        branch=_try_ref(root, ["symbolic-ref", "--quiet", "--short", "HEAD"]),
        head=_try_ref(root, ["rev-parse", "--verify", "HEAD"]),
        status_reason=reason,
        warning=warning,
    )
    return result


def _parse_status(status, result):
    dirty = 0
    for line in status.splitlines():
        if line.startswith("# branch.head "):
            result["branch"] = line[len("# branch.head ") :]
        elif line.startswith("# branch.oid "):
            result["head"] = line[len("# branch.oid ") :]
        elif line.startswith("# branch.upstream "):
            result["upstream"] = line[len("# branch.upstream ") :]
        elif line.startswith("# branch.ab "):
            ahead, behind = line.split()[2:4]
            result["ahead"], result["behind"] = int(ahead), -int(behind)
        elif line and not line.startswith("#"):
            dirty += 1
    result["dirty"] = dirty


def freshness(root):
    root = Path(root)
    if reason := _root_error(root):
        if reason == "git_cli_missing":
            fallback = _pure_python_freshness(root)
            if fallback is not None:
                return fallback
            return _unavailable("git_metadata_unavailable")
        return _unavailable(reason)
    result: dict[str, object] = {
        "available": True,
        "branch": None,
        "upstream": None,
        "head": None,
        "ahead": None,
        "behind": None,
        "dirty": None,
        "network_checked": False,
        "last_fetch_age_seconds": None,
    }
    try:
        status = _read(
            root,
            ["status", "--porcelain=v2", "--branch", "--untracked-files=normal"],
            timeout=_OPEN_STATUS_TIMEOUT,
        )
        _parse_status(status, result)
    except subprocess.TimeoutExpired:
        return _partial_freshness(
            root,
            result,
            "git_status_timeout",
            "Git repository detected; reading working-tree changes timed out. Changes are unknown.",
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return _partial_freshness(
            root,
            result,
            "git_status_unavailable",
            "Git repository detected; working-tree changes could not be read.",
        )

    # Fetch age is optional metadata; it must not invalidate observed status.
    fetch_path = _try_ref(root, ["rev-parse", "--git-path", "FETCH_HEAD"])
    if fetch_path:
        try:
            mtime = (root / fetch_path).stat().st_mtime
            result["last_fetch_age_seconds"] = max(0, int(time.time() - mtime))
        except OSError:
            pass
    if result["behind"]:
        result["warning"] = (
            "Local checkout is behind its cached upstream; prefer a fresh automatic-base worktree. Dirty files were not changed."
        )
    return result
