"""Explicit read-only project and operation queries.

These are allowlists over the existing runtime, never an alternate authorization
path. The mixed workspace/process facades keep their conservative annotations.
"""
from __future__ import annotations

from typing import Literal

from pydantic import model_validator
from shared.core_contracts import Workspace, Process

QUERY_TOOLS = frozenset({'project_query', 'task_query'})


class ProjectQuery(Workspace):
    operation: Literal['list', 'open', 'help', 'tree', 'tasks', 'status',
                       'routes', 'tests', 'map'] = 'list'
    capture_baseline: Literal[False] = False

    @model_validator(mode='after')
    def read_only_options(self):
        if 'capture_baseline' in self.options:
            raise ValueError('Read-only queries cannot capture a baseline')
        return self


class TaskQuery(Process):
    operation: Literal['list', 'get', 'wait', 'trace', 'diagnostics'] = 'list'


def register(tool, tools, schemas):
    from shared.core_output_schemas import build_core_output_schemas
    query_schemas = build_core_output_schemas(schemas, include_queries=True)
    specs = {
        'project_query': (ProjectQuery, 'Read authorized projects, project context without a baseline, directory trees, tool help, configured tasks, tests (operation=tests), routes and codebase map. Prefer this for read-only project discovery. No writes, commands or implicit project/task selection.', False),
        'task_query': (TaskQuery, 'Read or wait for existing authorized operation receipts, logs, traces and diagnostics. Never starts, cancels, or retries execution.', True),
    }
    for name, (model, description, local) in specs.items():
        tools[name] = tool(model, 'read', description, False, local)
        schemas[name] = query_schemas[name]
