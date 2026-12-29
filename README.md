# Codex Delegate

[![tests](https://github.com/WenyuChiou/codex-delegate/actions/workflows/test.yml/badge.svg)](https://github.com/WenyuChiou/codex-delegate/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

> [繁體中文](README_zh-TW.md) · [Runtime compatibility](skills/codex-delegate/references/runtime-compatibility.md)

Delegate bounded, implementation-heavy coding work to **OpenAI Codex CLI (`codex`)** through synchronous Bash/PowerShell wrappers — while keeping planning, review, and final acceptance in your primary agent (`v0.1.8`).

> Part of [ai-research-skills](https://github.com/WenyuChiou/ai-research-skills) and referenced in §13 of the [agentic AI learning roadmap](https://github.com/WenyuChiou/awesome-agentic-ai-zh).

---

## When to use (and when not to)

| Good fit | Keep in your primary agent |
|---|---|
| Multi-file implementation & boilerplate generation | Architecture and API design decisions |
| Mechanical refactors & large batch edits | Root-cause debugging & security review |
| Test scaffolding with runnable assertions | Ambiguous specs or completion verdicts |

> **Core rule:** Wrapper success (`exit 0`) is never final acceptance — always review the diff and run verification before accepting changes.

---

## Quick install

**1. Install via `ai-research-skills`:**

```bash
claude plugin marketplace add WenyuChiou/ai-research-skills
claude plugin install codex-delegate@ai-research-skills --scope user
```

**2. Make sure Codex CLI is on `$PATH`:**

```bash
npm install -g @openai/codex
codex --version
```

From a marketplace plugin, invoke `bash "${CLAUDE_PLUGIN_ROOT}/scripts/run_codex.sh"` (portable installs use `<skill-root>/scripts/run_codex.sh`).

| Client | How to load |
|---|---|
| **Claude Code** | Install via `ai-research-skills` marketplace above |
| **Antigravity / Codex CLI / Gemini CLI / Cursor** | Copy `skills/codex-delegate/` (`SKILL.md`, `scripts/`, `references/`) into workspace `.agents/skills/` or your host's skills directory |

---

## How it works

1. Write a task brief file defining allowed files, constraints, and acceptance checks.
2. Run the synchronous wrapper (`scripts/run_codex.sh` on Bash or `scripts/run_codex.ps1` on Windows PowerShell).
3. The wrapper enforces timeouts, emits sentinel files plus machine-readable `<log>.result.json`, and supports opt-in `--scope-check`.
4. Your primary agent reads the diff, runs tests, and accepts or rejects the result.

```bash
# Bash (macOS / Linux / Git Bash)
bash scripts/run_codex.sh --brief-file .ai/task.md --log-file .ai/task.log \
  --timeout 180 --scope-check --allowed src/target.py
```

```powershell
# Windows PowerShell 5.1+ (powershell or pwsh)
powershell -File scripts/run_codex.ps1 -BriefFile .ai\task.md -LogFile .ai\task.log `
  -Timeout 180 -ScopeCheck -Allowed src\target.py
```

On Windows PowerShell 5.1, ensure your execution policy allows running local `.ps1` scripts (see Microsoft's [`about_scripts`](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.core/about/about_scripts?view=powershell-5.1)).

---

## Relation to `openai/codex-plugin-cc` & sibling lanes

[`openai/codex-plugin-cc`](https://github.com/openai/codex-plugin-cc) is OpenAI's broker-based plugin suite for Claude Code; [`antigravity-delegate`](https://github.com/WenyuChiou/antigravity-delegate) provides the same synchronous brief/wrapper pattern backed by Google Antigravity CLI (`agy`). Pick the fit for your environment:

| Aspect | `codex-delegate` (this repo) | `openai/codex-plugin-cc` |
|---|---|---|
| Form | Single portable Claude Code skill (`Bash` + PowerShell) | Multi-command plugin suite (`Node.js 18.18+`) |
| Execution model | Thin **synchronous** wrapper: run → write `result.json` → exit | Persistent **broker** process with background jobs |
| Invocation & tracking | Skill brief + one-shot wrapper (`--strict-exit`, `--scope-check`) | Slash commands (`/codex:review`, `/codex:rescue`, `/codex:status`) |
| Review gate | Primary-agent acceptance checklist (`skills/codex-delegate/references/review-checklist.md`) | Optional `Stop`-hook review gate |
| Compatibility | Preserves `.ai` briefs, `result.json`/sentinels, Windows `node codex.js` shim bypass | Native broker runtime |
| Maintainer · License | Wenyu Chiou · MIT | OpenAI · Apache-2.0 |

`codex-delegate` also adapts prompt blocks from `openai/codex-plugin-cc`'s `gpt-5-4-prompting` skill (Apache-2.0) in [`codex-prompt-blocks.md`](skills/codex-delegate/references/codex-prompt-blocks.md).

---

## Repository layout & tests

```text
codex-delegate/
├── .claude-plugin/plugin.json
├── scripts/                      # Canonical wrappers (run_codex.sh, run_codex.ps1)
├── skills/codex-delegate/
│   ├── SKILL.md                  # Short steps the supervisor follows
│   ├── scripts/                  # Byte-identical portable mirrors
│   └── references/               # full-guide.md (long version), prompt blocks, checklists
└── tests/                        # Offline contract & PowerShell parity tests
```

Run the test suite:

```bash
python -m pytest -q
```

<details>
<summary>Release history (0.1.1 – 0.1.8) & compatibility details</summary>

- **`0.1.8`**: `SKILL.md` is about 2 KB instead of 15 KB; the long version moved to `references/full-guide.md` and loads only when needed. The wrappers are unchanged.
- **`0.1.7`**: Base-10 normalization (`10#$TIMEOUT`) for zero-padded `--timeout` values in `run_codex.sh`.
- **`0.1.6`**: Windows `node codex.js` shim bypass, opt-in `--stdin-prompt` / `-StdinPrompt`, MSYS2 `--brief-file` normalization, subdirectory Git `files_changed`, BOM-free PowerShell 5.1 sidecars, bounded `--timeout`, `--strict-exit`, and opt-in `--scope-check`.
- **`0.1.5`**: Bounded PowerShell startup probe.
- **`0.1.3` – `0.1.4`**: Optional `--effort` / `-Effort` and `--service-tier` / `-ServiceTier` pass-through (plus `CODEX_DELEGATE_EFFORT` / `CODEX_DELEGATE_SERVICE_TIER`).
- **`0.1.1` – `0.1.2`**: Compatibility fixes and removal of built-in default model pins.
- See [runtime/package compatibility](skills/codex-delegate/references/runtime-compatibility.md) for CLI versions, `-C` working directory behavior, and verification limits.

</details>

## License

MIT
