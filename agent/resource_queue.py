"""Atomic resource sets with FIFO conflict fairness, strict short-read bypass, and cancellation cleanup."""
from __future__ import annotations

import asyncio
import os
import sys
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path, PurePosixPath

from shared.util import DevError


@lru_cache(maxsize=4096)
def _path_scope(name: str):
    path = PurePosixPath(name)
    return path.anchor, path.parts


@dataclass(frozen=True)
class Claim:
    namespace: str
    kind: str
    name: str
    write: bool
    holder: str = 'file'

    def conflicts(self, other: Claim) -> bool:
        if self.namespace != other.namespace or self.kind != other.kind or not (self.write or other.write):
            return False
        if self.kind == 'service':
            return self.name == other.name
        left_anchor, left = _path_scope(self.name)
        right_anchor, right = _path_scope(other.name)
        return left_anchor == right_anchor and (left[:len(right)] == right or right[:len(left)] == left)


def overlaps(left, right) -> bool:
    return any(a.conflicts(b) for a in left for b in right)


class ResourceQueue:
    def __init__(self, *, clock=time.monotonic, bypass_seconds: float = 5.0):
        self.condition = asyncio.Condition()
        self.clock = clock
        self.bypass_seconds = bypass_seconds
        self.active: dict[object, tuple[str, tuple[Claim, ...], float]] = {}
        self.waiting: list[tuple[object, str, tuple[Claim, ...]]] = []

    def _can_bypass_waiter(self, my_claims: tuple[Claim, ...], waiter_claims: tuple[Claim, ...]) -> bool:
        """Allow short read-only file ops to overtake queued process holders stuck behind a >5s active command.

        Never overtakes an active conflicting holder and never overtakes a queued
        file edit/write (preserving read-your-writes ordering).
        """
        if not my_claims or any(c.write or c.holder != 'file' for c in my_claims):
            return False
        if any(c.holder != 'process' for c in waiter_claims if any(m.conflicts(c) for m in my_claims)):
            return False
        now = self.clock()
        long_active = [
            started
            for _, held, started in self.active.values()
            if (now - started) >= self.bypass_seconds and overlaps(waiter_claims, held)
        ]
        return bool(long_active)

    def _next_bypass_delay(self, my_claims: tuple[Claim, ...]) -> float | None:
        if not my_claims or any(c.write or c.holder != 'file' for c in my_claims):
            return None
        now = self.clock()
        delays = [
            max(0.05, self.bypass_seconds - (now - started))
            for _, _, started in self.active.values()
            if (now - started) < self.bypass_seconds
        ]
        return min(delays) if delays else None

    @asynccontextmanager
    async def slot(self, operation_id, claims, on_wait):
        token = object()
        claims_tuple = tuple(claims)
        entry = (token, operation_id, claims_tuple)
        try:
            async with self.condition:
                self.waiting.append(entry)
                while True:
                    blockers = [identifier for identifier, held, _ in self.active.values() if overlaps(claims_tuple, held)]
                    for waiter, identifier, requested in self.waiting:
                        if waiter is token:
                            break
                        if overlaps(claims_tuple, requested) and not self._can_bypass_waiter(claims_tuple, requested):
                            blockers.append(identifier)
                    if not blockers:
                        break
                    on_wait(blockers[:64])
                    delay = self._next_bypass_delay(claims_tuple)
                    if delay is not None:
                        try:
                            await asyncio.wait_for(self.condition.wait(), timeout=delay)
                        except asyncio.TimeoutError:
                            pass
                    else:
                        await self.condition.wait()
                self.waiting.remove(entry)
                self.active[token] = (operation_id, claims_tuple, self.clock())
            yield
        finally:
            async with self.condition:
                if entry in self.waiting:
                    self.waiting.remove(entry)
                self.active.pop(token, None)
                self.condition.notify_all()


PATH_READ_TOOLS = frozenset({'fs_tree', 'fs_read', 'fs_read_many', 'fs_search', 'project_knowledge_query'})


def canonical_path(path):
    name = Path(path).expanduser().resolve().as_posix()
    return name.casefold() if os.name == 'nt' or sys.platform == 'darwin' else name


def claims_for(engine, tool, project, args, root):
    if tool == 'project_knowledge_build':
        raw_paths = args.get('paths') or ['.']
        try:
            return [Claim('agent', 'path', canonical_path(engine.path(root, p)), True, 'file') for p in raw_paths]
        except (DevError, OSError):
            return [Claim('agent', 'path', canonical_path(root), True, 'file')]
    if tool in PATH_READ_TOOLS:
        if tool == 'fs_read_many':
            paths = [it['path'] for it in args['items']] if args.get('items') else list(args.get('paths', []))
        elif tool == 'project_knowledge_query':
            paths = list(args.get('paths') or ['.'])
        else:
            paths = [args['path']]
        try:
            return [Claim('agent', 'path', canonical_path(engine.path(root, path)), False, 'file') for path in paths]
        except (DevError, OSError):
            if tool not in {'fs_read_many', 'project_knowledge_query'}:
                raise
            return [Claim('agent', 'path', canonical_path(root), False, 'file')]
    if tool == 'edit' and args.get('changes'):
        paths = [change['path'] for change in args['changes']] + [change['destination'] for change in args['changes'] if change.get('destination')]
        return [Claim('agent', 'path', canonical_path(engine.path(root, path, False)), True, 'file') for path in paths]
    if tool in {'read', 'write', 'edit', 'download_artifact'}:
        if tool == 'read' and isinstance(args.get('options'), dict) and args['options'].get('paths'):
            try:
                return [Claim('agent', 'path', canonical_path(engine.path(root, p)), False, 'file') for p in args['options']['paths']]
            except (DevError, OSError):
                return [Claim('agent', 'path', canonical_path(root), False, 'file')]
        path = engine.path(root, args['path'], False).resolve()
        return [Claim('agent', 'path', canonical_path(path), tool != 'read', 'file')]
    if tool not in {'exec', 'routed_exec'}:
        return []
    if args.get('task'):
        task = engine.config.get('tasks', {}).get(args['task'], {})
        return [Claim('agent', 'path', canonical_path(root), not task.get('allow_read_concurrency', False), 'process')]
    remote = project.get('_ssh_target')
    namespace = f"ssh:{remote['resource_id']}" if remote else 'agent'
    cwd = Path(args['cwd']).expanduser()
    if not cwd.is_absolute():
        cwd = root / cwd
    context = project.get('_route_context') or {}
    direct_shell = (context.get('source_key', '').startswith('device:')
                    and context.get('family') == 'shell' and args.get('action', 'shell') == 'shell')
    claims = [Claim('agent', 'path', canonical_path(root), True, 'process')] if tool == 'routed_exec' and not direct_shell else []
    for resource in args['resources']:
        name = resource['name']
        if resource['kind'] == 'path':
            if remote:
                if '..' in PurePosixPath(name).parts:
                    raise DevError('INVALID_RESOURCE', '远程资源路径不接受 ..，请使用绝对路径')
                name = '/' if not PurePosixPath(name).is_absolute() else str(PurePosixPath(name))
            else:
                path = Path(name).expanduser()
                name = canonical_path(path if path.is_absolute() else cwd / path)
        claims.append(Claim(namespace, resource['kind'], name, resource['mode'] == 'write', 'process'))
    return claims
