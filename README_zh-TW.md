# Codex Delegate

[![tests](https://github.com/WenyuChiou/codex-delegate/actions/workflows/test.yml/badge.svg)](https://github.com/WenyuChiou/codex-delegate/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

> [English](README.md) · [執行時期相容性](skills/codex-delegate/references/runtime-compatibility.md)

透過同步的 Bash／PowerShell wrapper，將高實作量、低架構風險的編碼任務委派給 **OpenAI Codex CLI (`codex`)** 執行，同時把規劃、審查與最終驗收留在主控 agent（目前版本：`0.1.8`）。

> 屬於 [ai-research-skills](https://github.com/WenyuChiou/ai-research-skills) 生態，並收錄於 [**agentic AI 學習路線圖**](https://github.com/WenyuChiou/awesome-agentic-ai-zh) §13。

---

## 適用場景（與不適用場景）

| 適合交給 `codex-delegate` | 必須留在主控 agent 親自處理 |
|---|---|
| 多檔案實作、樣板（boilerplate）生成 | 架構與 API 邊界決策 |
| 機械式重構、大範圍規則替換 | 根本原因除錯（root-cause debugging）與安全性審查 |
| 有明確斷言可測的測試骨架撰寫 | 需求尚未釐清的任務或最終完成判定 |

> **核心原則：** Wrapper 回傳成功（`exit 0`）不等於任務驗收通過，最終 diff 審查與測試判定仍由主控 agent 負責。

---

## 快速安裝

**1. 從 `ai-research-skills` 安裝：**

```bash
claude plugin marketplace add WenyuChiou/ai-research-skills
claude plugin install codex-delegate@ai-research-skills --scope user
```

**2. 確認系統 `$PATH` 已安裝 Codex CLI：**

```bash
npm install -g @openai/codex
codex --version
```

使用 marketplace plugin 時請呼叫 `bash "${CLAUDE_PLUGIN_ROOT}/scripts/run_codex.sh"`（直接安裝 skill 目錄時使用 `<skill-root>/scripts/run_codex.sh`）。

| 客戶端 | 載入方式 |
|---|---|
| **Claude Code** | 使用上方 `ai-research-skills` marketplace 指令安裝 |
| **Antigravity / Codex CLI / Gemini CLI / Cursor** | 將 `skills/codex-delegate/`（保留 `SKILL.md`、`scripts/`、`references/`）複製到工作區 `.agents/skills/` 或目標工具的 skills 目錄 |

---

## 核心流程與用法

1. 先撰寫任務書（brief），定義允許修改的路徑、限制與驗收檢查。
2. 透過同步 wrapper 執行 Codex（Bash 用 `scripts/run_codex.sh`，Windows PowerShell 用 `scripts/run_codex.ps1`）。
3. Wrapper 會控管逾時、輸出 sentinel 與機器可讀的 `<log>.result.json`，並支援可選 `--scope-check`。
4. 主控 agent 檢視 diff 與測試結果後再決定是否採納。

```bash
# Bash (macOS / Linux / Git Bash)
bash scripts/run_codex.sh --brief-file .ai/task.md --log-file .ai/task.log \
  --timeout 180 --scope-check --allowed src/target.py
```

```powershell
# Windows PowerShell 5.1+ (powershell 或 pwsh)
powershell -File scripts/run_codex.ps1 -BriefFile .ai\task.md -LogFile .ai\task.log `
  -Timeout 180 -ScopeCheck -Allowed src\target.py
```

在 Windows PowerShell 5.1 執行時，請確認執行原則允許執行本機 `.ps1` 指令碼（詳見 Microsoft [`about_scripts`](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.core/about/about_scripts?view=powershell-5.1) 說明）。

---

## 與 `openai/codex-plugin-cc` 及相鄰通道的關係

[`openai/codex-plugin-cc`](https://github.com/openai/codex-plugin-cc) 是 OpenAI 官方以常駐 broker 為核心的 Claude Code plugin；[`antigravity-delegate`](https://github.com/WenyuChiou/antigravity-delegate) 則是以 Google Antigravity CLI（`agy`）執行相同同步 brief／wrapper 模式。可依需求選擇：

| 面向 | `codex-delegate`（本 repo） | `openai/codex-plugin-cc` |
|---|---|---|
| 形式 | 單一可攜式 Claude Code skill（`Bash` + PowerShell） | 多指令 plugin 套件（需 `Node.js 18.18+`） |
| 執行模型 | 輕量**同步** wrapper：執行 → 寫 `result.json` → 結束 | 常駐 **broker** process + 背景任務 |
| 呼叫與追蹤 | 任務書 + 單次執行（含 `--strict-exit`、`--scope-check`） | Slash 指令（`/codex:review`、`/codex:rescue`、`/codex:status`） |
| 審核關卡 | 主控 agent 驗收清單（`skills/codex-delegate/references/review-checklist.md`） | 可選的 `Stop`-hook review gate |
| 相容性 | 保留 `.ai` 任務書、`result.json`／sentinel、Windows `node codex.js` shim 繞過 | 原生 broker 執行期 |
| 維護者 · 授權 | Wenyu Chiou · MIT | OpenAI · Apache-2.0 |

`codex-delegate` 亦改編了 `openai/codex-plugin-cc` 中 `gpt-5-4-prompting`（Apache-2.0）的提示詞區塊至 [`codex-prompt-blocks.md`](skills/codex-delegate/references/codex-prompt-blocks.md)。

---

## 目錄結構與離線測試

```text
codex-delegate/
├── .claude-plugin/plugin.json
├── scripts/                      # 根目錄規範 wrapper（run_codex.sh、run_codex.ps1）
├── skills/codex-delegate/
│   ├── SKILL.md                  # 主控照著做的精簡步驟
│   ├── scripts/                  # 與根目錄逐位元組一致的套件複本
│   └── references/               # full-guide.md（完整版）、提示詞區塊與驗收清單
└── tests/                        # 離線合約與 PowerShell 一致性測試
```

執行測試：

```bash
python -m pytest -q
```

<details>
<summary>版本更新紀錄（0.1.1 – 0.1.8）與相容性細節</summary>

- **`0.1.8`**：`SKILL.md` 從 15 KB 縮到約 2 KB，完整版移到 `references/full-guide.md`，需要時才載入。wrapper 沒有改動。
- **`0.1.7`**：修正 `run_codex.sh` 對補零 `--timeout` 值的十進位解析（`10#$TIMEOUT`）。
- **`0.1.6`**：Windows `node codex.js` shim 繞過、可選 `--stdin-prompt` / `-StdinPrompt`、MSYS2 `--brief-file` 正規化、子目錄 Git `files_changed`、無 BOM 的 PowerShell 5.1 sidecar、具上限 `--timeout`、`--strict-exit` 與可選 `--scope-check`。
- **`0.1.5`**：具逾時上限的 PowerShell 啟動探測。
- **`0.1.3` – `0.1.4`**：可選 `--effort` / `-Effort` 與 `--service-tier` / `-ServiceTier`（含 `CODEX_DELEGATE_EFFORT`、`CODEX_DELEGATE_SERVICE_TIER` 預設值）。
- **`0.1.1` – `0.1.2`**：相容性修補並移除內建預設模型鎖定。
- 詳見 [執行時期相容性紀錄](skills/codex-delegate/references/runtime-compatibility.md) 中的 CLI 版本、`-C` 工作目錄行為與驗證邊界。

</details>

## 授權

MIT
