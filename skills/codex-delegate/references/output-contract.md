# Codex wrapper output contract

Every wrapper run leaves machine-readable status at `<log-file>.result.json`. This is the *transport* contract; Claude still owns acceptance.

## Exact usage telemetry (`codex exec --json`)

For cost accounting, prefer `codex exec --json` over log-size estimation:
canonical usage = `input + cache_read + cache_write + output` tokens, with
reasoning tokens reported separately (not folded into the total). This path
produced 7/7 exact usage rows in the fable-method-harness v3 activation
probe (2026-07-15) and is the recommended way to record per-round cost in
handoff replies (`references/handoff-protocol.md`).

## Schema

```json
{
  "status": "success|fallback|error",
  "delegate": "codex",
  "model": "codex/<model>",
  "reasoning_effort": "<level passed, e.g. high>|default",
  "service_tier": "<tier passed, e.g. fast>|default",
  "log_file": "<path>",
  "output_file": "<path or empty>",
  "summary": "",
  "risks": [],
  "files_changed": ["path/changed_by_codex.py"],
  "tests_run": [],
  "scope_check": {"passed": true, "exit_code": 0},
  "timestamp_utc": "2026-04-24T00:00:00Z"
}
```
(`scope_check` is included when `--scope-check` / `-ScopeCheck` is passed, and omitted otherwise.)

## Which fields the wrapper fills

| Field | Source | Notes |
|---|---|---|
| `status` / `delegate` / `model` / `log_file` / `output_file` / `summary` / `timestamp_utc` | wrapper | always written |
| `reasoning_effort` | wrapper | always written (manifest `0.1.3`+): the effort passed as `-c model_reasoning_effort`, or `default` when none was passed and Codex's configured value applied |
| `service_tier` | wrapper | always written (manifest `0.1.4`+): the tier passed as `-c service_tier="<tier>"`, or `default` when none was passed and Codex's configured value applied |
| `files_changed` | wrapper, **auto-derived** | Before/after dirty-path status and content fingerprints, using NUL-delimited Git records. Includes additional edits to already-dirty tracked or untracked files, deletions, renames, and dirty paths restored to clean; unchanged pre-existing dirty files are excluded. Empty `[]` when Git is unavailable, the directory is not a work tree, or no observable delta exists. Logs/sidecars are written after the snapshot. This is best-effort observation, not proof of authorship: concurrent edits, ignored files, unreadable paths, and changes inside submodules need an independent audit. Reconcile with the actual candidate tree and run-specific baseline before acceptance. |
| `tests_run` | **not auto-filled** — stays `[]` | The wrapper cannot see which tests ran: Codex runs them inside its own sandbox process and the wrapper only captures stdout. Treat `tests_run` as Claude's to fill during acceptance — run the brief's verification commands yourself and record them. |
| `risks` | **not auto-filled** — stays `[]` | Risk assessment is a judgment call; it stays Claude's job. |
| `scope_check` | wrapper (when `--scope-check` / `-ScopeCheck` is passed) | `{"passed": true\|false, "exit_code": <rc>}` from post-run `research-hub context check-scope --no-compile`. Always evaluated regardless of Codex exit code for auditability. If Codex exited `0` and `check-scope` fails, `status` becomes `"error"`, `<log>.error` is written, `<log>.done` is removed, and the wrapper exits `3`. |

## Status semantics

| Status | Meaning | Claude's next move |
|---|---|---|
| `success` | Codex exited 0; no quota or hard error detected | Read the diff, run verification, decide acceptance |
| `fallback` | Codex hit quota / rate limit | Take the work over directly in Claude |
| `error` | Codex exited non-zero, timed out (`124`), or failed `--scope-check` (`3`) | Read `<log>.error` and `<log>` to diagnose |

The wrapper keeps the historical `fallback` exit code of `0` by default; pass `--strict-exit` / `-StrictExit` to exit `4` on quota fallback. Timeout (`--timeout` / `-Timeout`) exits `124`, pre-run validation/guard/snapshot failure exits `2`, and post-run `--scope-check` failure on an otherwise exit-0 Codex run exits `3`. A caller must read `status`; an exit code alone is not a successful task. A bare `429` in task output is not classified as quota: numeric matching requires HTTP/status context. Quota classification is still a text heuristic, not a native error code or automatic fallback execution.

## Quota fallback sentinel

When the wrapper detects a quota or rate-limit failure, it writes a sibling `<log-file>.fallback_claude` sentinel file alongside the log and sets `result.json` `status` to `fallback`. Claude must then:

1. Read the sentinel and `result.json` to confirm the fallback path.
2. Take the work over directly in the current session, using the same task brief.
3. Not retry the Codex call — quota errors do not resolve quickly, and retry loops just burn context.

The sentinel is a marker, not a payload. Its presence + the `fallback` status are the contract; its content is informational.

## Why `success` is not acceptance

The wrapper only proves the delegate run finished. It does not verify:

- whether the diff matches your brief
- whether tests actually pass
- whether scope was respected
- whether the change is safe to ship

Always reopen the changed files, run the verification commands listed in the task brief, and only then declare success.
