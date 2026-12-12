# CodePier development plan for workspace test routing through RCH

**Proposed design · 12 December 2026 · Source baseline `cb17e2c`**

## Outcome

An administrator enables **Require RCH for tests** once in a CodePier workspace. An agent marks a request with `action="test"` and supplies the test script or a named task. CodePier picks the configured Runner and sends the test through RCH. The agent receives the output, exit status and remote job identity through the existing operation.

The rule covers existing and future projects in the workspace. No project-specific installation, browser script, shell profile edit or agent knowledge of a worker name is required. Each participating Runner still needs its owner's RCH opt-in.

### Example agent calls

An agent can run an existing repository script directly through the proposed `exec` interface.

```json
{
  "project": "project-a",
  "action": "test",
  "argv": ["bash", "scripts/test.sh", "--unit"],
  "idempotency_key": "project-a-unit-001"
}
```

An administrator can also register a named test. The agent discovers names with `project_query(operation="tests", project="project-b")` and calls the same interface.

```json
{
  "project": "project-b",
  "action": "test",
  "task": "unit",
  "idempotency_key": "project-b-unit-001"
}
```

Use a fresh key for each intended run. Retries of that request keep the same key. A named task is optional. Different projects may use different scripts under the same workspace policy.

### How dispatch works

```text
Agent calls exec
    ├── action=test
    │     → Hub authorizes project and resolves workspace + project hooks
    │     → Hub resolves task to argv if needed
    │     → Runner validates RCH readiness
    │     → RCH runs the script once on a worker
    │     → CodePier returns the original operation and remote result
    ├── action=git   → existing Git route
    └── action=shell → existing shell route
```

The RCH requirement applies to explicit tests. Shell text such as `bash scripts/test.sh` stays on the shell route. A Runner's PATH shims may independently offload a command. A mandatory test hook alone cannot enforce where every unrestricted shell command runs.

## Reuse the existing implementation

| Layer | Existing implementation | Work to deliver |
|---|---|---|
| Agent interface | [Exec](../shared/core_contracts.py) already accepts `action="test"` | Make direct scripts and named tasks discoverable with that selector |
| Policy | [Execution settings](../hub/workspace_api.py) and [hook planner](../shared/execution_hooks.py) already support workspace and project rules | Expose the configuration in the panel, show inheritance and protect existing settings |
| Dispatch | [Project routing](../hub/project_routing.py) selects a plan, then resolves named tests | Normalize the public request before selecting the plan and show the effective route |
| Runner | [RCH adapter](../agent/routed_execution.py) handles remote execution, per-operation state and recovery | Support the verified shared workspace mode directly and surface readiness failures |
| Operator tools | [Runner settings](RUNNER_SETTINGS.md) control local opt-in | Link to the existing device settings and distinguish saved configuration from a verified job |

The existing `space_execution_settings` and `project_execution_settings` records already store hooks and named tests. Start with those records. Keep one planner and one job lifecycle.

## Implementation sequence

### 1. Accept the test request at the public boundary

- [ ] Use `action="test"` as the only test selector for `exec`. Keep `action="shell"` as the default and preserve `action="git"`. Reject unknown actions and extra fields before dispatch. Treat equivalent requests with the same key as one operation.
- [ ] Support exactly one of `argv` or `task` for tests. Preserve argument boundaries, reviewed working directory and timeout limits. Reject raw `command` strings for tests. Continue rejecting caller environment overrides for RCH and unsafe task overrides.
- [ ] Update [unified translation](../shared/unified_contracts.py), [Hub tool descriptions](../hub/unified_tools.py) and generated full and compact MCP schemas. In the unified catalog the outer action remains `exec` and the selector goes inside `args`. Preserve `args.action="test"` for existing clients. Leave whole-VPS SSH and session operations unchanged.
- [ ] Teach agents to use the explicit test selector when asked to run tests. Show direct scripts, named tasks and how to observe a pending operation in tool help.

**Exit check** — Both catalogs support direct scripts and named tasks. Invalid actions and extra fields fail before launching a process. An agent can discover and invoke tests without supplying RCH arguments.

### 2. Make the Runner integration self-contained

- [ ] Retain the device owner's enable switch and executable path. Show separate states for disabled, missing executable, incompatible client, ready for dispatch and last verified execution.
- [ ] Add a Runner-local workspace mode selection with the existing behavior as the default and an explicit **verified shared workspace** option for mapped NFS deployments. Keep it separate from RCH's existing job versus compilation mode. Update Runner validation, settings metadata and `plan_rch` together.
- [ ] In shared job mode generate `rch exec --workspace shared --job -- <argv...>`, retaining any configured tool and result options. Validate the supported flags and the mapping. Return a clear error if the source cannot be shared. Never silently change to a mirror transfer or run locally.
- [ ] Preserve `RCH_REQUIRE_REMOTE=1`, the per-operation `RCH_STATE_HOME`, the configured worker or profile, and existing source holds. Verify that the wrapper honors the state directory using the existing isolated job probe. Keep worker selection under administrator control.
- [ ] Keep the current Runner adapter during migration. Remove its dependency only after the native invocation passes the same remote checks using the stable RCH executable. Do not alter unrelated Runner or shell settings.

**Why this matters** — The deployment on `claude1` needed an adapter because plain `exec --job` used a mirror path that failed its disk check. The explicit shared invocation succeeded. A separate wrapper issue previously prevented CodePier from finding the correct job record.

**Exit check** — With PATH shims absent in a test Runner, CodePier can launch an arbitrary test script through its configured RCH executable, associate exactly one remote job and return its terminal status.

### 3. Add workspace and project controls to the panel

- [ ] Add **Resources → Execution → Test routing** to the workspace management UI. Use [web/spaces.js](../web/spaces.js) and a reusable editor for workspace and project scope. Keep Runner enablement under **Devices → Runner settings**.
- [ ] Show the effective provider, policy source, selected Runner and readiness. Allow administrators with the existing `resources` permission to enable **Require RCH for tests**, optionally select a worker or profile, and preview affected projects and conflicts. Leave worker selection automatic unless pinned. Explain that local fallback is disabled when required.
- [ ] Allow named tests with name, description, argv as separate entries, relative cwd and timeout. Show inherited definitions and project overrides. Direct argv remains available even when no tasks are configured.
- [ ] Read and save through the existing versioned endpoints below. Preserve unrelated hooks, tests, ordering and advanced fields. Change only the rule the administrator selected. Use `expected_version` and a fresh mutation key. Reload and show conflicts on stale writes. Discard drafts on workspace or identity changes.
- [ ] Preserve mandatory workspace rules. A project may add a compatible requirement or deny tests. A conflicting worker policy must fail visibly, and identical rules must dispatch only once. Disabling a project rule cannot remove an inherited workspace rule.
- [ ] Show a review of changes and a separate **Run verification** action. Saving, previewing and opening the panel must never start tests.

| Scope | Existing GET and PUT endpoint |
|---|---|
| Workspace default | `/api/spaces/{space_id}/execution` |
| Project-specific settings | `/api/projects/{project_id}/execution` |

The panel should generate an entry like this in `settings.hooks`. Administrators should never have to write this JSON.

```json
{
  "name": "remote-tests",
  "actions": ["test"],
  "handler": "require_rch",
  "rch": {"mode": "job", "require_remote": true}
}
```

**Exit check** — One workspace save changes test discovery to `provider="rch"` for two unrelated projects and a newly created project. A separate workspace remains unchanged. No configuration script is needed.

### 4. Make execution and failures visible

- [ ] Reuse the existing plan for discovery, preview and dispatch. Display the configured route independently of the actual execution result. Identify the Runner, worker, operation ID, remote build ID, exit code and terminal acknowledgement where available.
- [ ] Preserve output and nonzero test exits. Distinguish policy rejection, unavailable worker, failed remote test and uncertain completion. A selected worker alone cannot establish that a test ran.
- [ ] Keep observation, recovery and cancellation tied to the original operation with `process(operation="rch_job")`. An interrupted connection or missing terminal acknowledgement must retain the existing hold and recovery path. Never retry by silently starting a second test.
- [ ] Update [project routing](PROJECT_ROUTING.md), [Runner settings](RUNNER_SETTINGS.md) and [core tools](CORE_TOOLS.md). Regenerate web assets with `scripts/build_web_assets.py` and check them with `--check`.

**Exit check** — From the operation detail, an operator can determine where a test ran, whether it finished, and how to recover it without replaying the command.

## Validation and release

| Test area | Required evidence |
|---|---|
| API and MCP contracts | Direct and named tests, both catalogs, duplicate keys, invalid actions and extra fields, shell, Git and SSH regressions |
| Policy and panel | Workspace inheritance, project conflicts, preservation of unrelated settings, permission denial, stale saves, workspace switching, desktop and narrow-screen layouts |
| Runner and job tracking | Missing or disabled RCH, unsupported shared mode, unavailable worker, isolated state, argument quoting, cancellation and lost acknowledgements. No local replay |
| Real worker | Two projects, different test scripts, one named call and one direct argv call. Confirm `provider=rch`, a matching acknowledged remote job and worker-side execution for each |
| Negative acceptance | A test deliberately exits nonzero once. An unavailable-worker fixture starts zero local tests. Shell and Git retain their existing routes |

Extend `tests/test_routing_contracts.py`, `tests/test_project_routing.py`, `tests/test_project_routing_browser.py`, `tests/test_routing_durability.py`, `tests/test_runner_settings.py` and `tests/test_v221_post_sync_hardening.py`. Run the focused suites, web asset checks and the repository regression checks on the designated test worker. Use disposable fixtures for failure scenarios.

1. **Develop** the test routing and Runner changes behind the existing opt-in. Ship the panel with routing unchanged for unconfigured workspaces.
2. **Pilot** in a test workspace. Keep a snapshot of the original settings and use a synthetic script that prints the worker hostname and a unique run ID. Verify that the agent receives the same ID and RCH records one remote execution. Test with the ordinary shell shims disabled in the isolated pilot.
3. **Roll out** to the intended workspace after its Runners pass readiness checks. Confirm the effective policy and run the two-project acceptance test. Record the deployed versions and operation IDs.
4. **Roll back** by restoring the prior versioned hook settings and Runner configuration independently. Preserve active jobs and their original recovery records. If remote execution must remain mandatory while unavailable, use the existing test denial policy until repaired.

The feature is complete when an administrator can set it up entirely through CodePier and an agent can run both test forms across projects with no project-specific routing code.
