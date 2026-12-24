# Workspace folders, shared storage and execution

Folder inventory identifies one Device directory. Storage Pool inventory maps a
logical base to existing per-Device mounts and owns required file/shell defaults.
A workspace imports either as one source with a path scope, capabilities and
selected mappings. A Project has one source and `.` or a bounded descendant;
a Pool does not require a wrapper Folder. Runner realpath/symlink checks remain.

Shell inherits Project → source → Pool. Files inherit source → Pool independently.
Overrides can only narrow the selected source and Pool shell limits; excluding a
required inherited default demands a valid override. Direct Folders only use their
own Device. Empty extra allowlists mean all eligible provided mappings. Separate
workspace Device bindings grant independent Device operations and are unnecessary
for source routing or VPS launchers. Defaults never retarget accepted work or fail
over. Structured cwd/file paths are mapped; arbitrary shell strings are not rewritten.

Configured test recipes and before-dispatch RCH hooks remain separate from the
chosen launcher. A normal shell string is not guessed to be a test by a regex.
Shared-source holds use source identity/path across workspaces, not mount spelling.
They do not lock external writers or imply identical clones were synchronized.

When a shared source is busy, the Hub returns the queued operation ID immediately.
`wait_reason=source_busy` means another operation is using the source.
`wait_reason=source_needs_review` means an earlier operation has an uncertain
outcome. Recover the original job or confirm it has stopped before releasing
its hold. Use `task_query` with the queued ID to check progress. If the first
dispatch deadline passes, the unsent operation fails with `QUEUE_EXPIRED`.
The earlier operation keeps its hold.

See [Workspace setup and contracts](WORKSPACES.md) for the complete development model.

## Require RCH for tests

1. Have each participating Runner owner enable [RCH](RUNNER_SETTINGS.md#rch-test-dispatch).
   The Runner needs shell access for the project and a writable source that allows commands.
2. With workspace `resources` permission open **Resources → Execution → Test routing**
   and choose the workspace. Open **工作空间策略** and select **Require RCH for tests**.
   Leave Worker blank for automatic selection or pin a worker. The editor preserves
   existing profile values. RCH 2.1.36 does not apply profile presets.
3. Optionally define named tests. Enter the program and each argument separately,
   including arguments with spaces. Use a relative working directory and a timeout in
   seconds. Agents can also supply direct argv without defining any tasks.
4. Preview the affected projects, Runner and policy sources. Resolve conflicting
   requirements before saving. New projects inherit the saved workspace policy.
   The project editor can override a named test, add an identical requirement or
   deny tests. Removing its own rule leaves the workspace policy intact.
5. Use **运行验证** on a project to submit one `hostname` test. This requires project
   execution permission. Opening, previewing and saving settings do not submit tests.
   Check the original receipt for the actual worker, remote build ID and terminal
   acknowledgement. A pass requires both the client (`exit_code`) and the confirmed
   remote test (`rch.exit_code`) to exit zero. A missing terminal acknowledgement,
   build ID or remote exit code leaves the operation in `needs_review`.
   `RCH-I001` means no eligible worker and `RCH-I003` means insufficient free slots.
   The last verified panel execution is historical, independent
   of the current configuration.

The editor reads and updates `/api/spaces/{space_id}/execution` or
`/api/projects/{project_id}/execution` using the saved version and a mutation key.
`?details=true` includes effective routes. POST to the matching `/preview` path
evaluates a draft with the dispatch planner. POST to a project's `/verify` path
requires a saved RCH policy and goes through normal operation admission.

The policy applies to [explicit tests](CORE_TOOLS.md#显式测试). Shell commands,
including a script with the same name, follow the shell route. Independent PATH
shims can still offload commands. A mandatory hook disables CodePier fallback.
Use a test denial rule during outages if the remote requirement must stay in force.

To roll back, restore the original settings at each scope with the latest
`expected_version` and a fresh key. Restore Runner settings independently.
Keep the original Runner, state directory, source and access available for
outstanding jobs. A policy change cannot redirect an earlier job. Observe,
recover or cancel it with its original connection and operation ID.
