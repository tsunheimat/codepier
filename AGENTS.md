# CodePier Repository Guide

## Layout

- `hub/`: FastAPI Hub server, SQLite schema (`hub/schema.sql`), auth/OIDC/OAuth, MCP (`/mcp`, `/admin/mcp`), and workspace routing.
- `agent/`: Runner daemon, filesystem/patch/search tools, shell/session/RCH/OpenSSH execution, and local settings CLI.
- `shared/`: Shared protocol contracts, config parsers, redaction, and single `VERSION` (`shared/util.py`).
- `web/src/`: Preact + TypeScript WebUI built via `web/mcp-apps/` (`esbuild`) into `web/core/bundle.js` and `web/app.css`.
- `scripts/`: Asset build, release checks, lockfile tooling, and CI test runners.
- `tests/`: Pytest unit, integration, and Playwright browser suites.

## Build, Lint & Test Commands

```bash
# Python static checks
.venv/bin/python -m ruff check agent hub shared scripts tests
.venv/bin/python -m mypy

# Frontend typecheck, format, build & asset manifest
./web/mcp-apps/node_modules/.bin/tsc -p web/mcp-apps/tsconfig.json
npm --prefix web/mcp-apps run format:check
npm --prefix web/mcp-apps run build
.venv/bin/python scripts/build_web_assets.py
.venv/bin/python scripts/build_web_assets.py --check

# Release hygiene & tests
.venv/bin/python scripts/check_release.py
.venv/bin/python -m pytest -q -m smoke
.venv/bin/python -m pytest -q <test_file.py>
.venv/bin/python scripts/run_fast_ci.py --tier unit --workers 4 --batch-size 16 --output .work/fast-unit
```
