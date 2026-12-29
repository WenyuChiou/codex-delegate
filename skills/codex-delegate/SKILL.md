---
name: codex-delegate
description: Hand bounded, mechanical coding work (batch edits, boilerplate, pattern refactors, test scaffolds) to OpenAI Codex CLI, then check what comes back. Use when the user says "用 codex" or "delegate to codex", or a stable-pattern edit spans many files. Not for architecture, security, governance files, or finding a root cause.
---
# codex-delegate

You plan, scope and accept. Codex only edits; it never commits.

1. Run `codex --version`. If it fails, tell the user and stop.
2. Note `git status --short`, then write the brief to `.ai/codex_task_<slug>.md`: goal, files in scope, files not to touch, exact identifiers, and a runnable acceptance check.
3. Run it inline (never `Start-Process`, never `&> file`):
   `bash "${CLAUDE_PLUGIN_ROOT}/scripts/run_codex.sh" --brief-file .ai/codex_task_<slug>.md --repo "$PWD" --timeout 540`
   Give the Bash call a 600000 ms timeout. Installed as a plain skill, not a plugin: use `<skill folder>/scripts/run_codex.sh`.
   Optional: `--model <id>`, `--effort <level>`. Raw form, which writes no result file: `codex exec --sandbox workspace-write -C "$PWD" "<prompt>" </dev/null`.
4. Exit 2 means it did not start, and an old result file may still be there. Otherwise read `.ai/codex_task_<slug>.txt.result.json`. `success` means the process ended, not that the work is right. `fallback` means the quota is used up: do the work yourself and say so. `error`: read `<log>.error`.
5. Accept it yourself. Codex saying "done, tests pass" is not evidence. It is known to edit files outside the scope, skip files, and add things nobody asked for. Compare `git status --short` and `git diff --stat` with the scope, search every in-scope file for leftovers of the old pattern, run the acceptance check, read the diff, and fix or revert what is wrong.
6. Tell the user what Codex got wrong and what you fixed.

More detail (all flags, the result file, parallel runs, compatibility): [references/full-guide.md](references/full-guide.md).
