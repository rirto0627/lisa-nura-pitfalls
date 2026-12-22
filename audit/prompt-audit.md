# 提示稽核報告（2026-12-23）

## 範圍與假設
- **專案根目錄：** 本次工作階段的資料夾（含子資料夾 `lisa-nura-pitfalls`）。
- **目標模型：** `claude-sonnet-5-6`（執行本次稽核的模型）。
- **套用狀態：** 稽核當下未改任何檔案；之後已套用 `prompt-audit.diff`（路徑相對於 `~/.claude/skills/`）。**這些修改都在使用者層級，會影響所有專案。**
- **沒有 git 歷史：** 有問題的檔案都在專案外，沒有執行任何 git 指令。
- **專案內沒有指示檔**（沒有 CLAUDE.md、AGENTS.md、rules、專案 skills）；上層目錄、`~/.claude/CLAUDE.md`、組織管理檔都不存在；記憶目錄是空的。
- **逐行讀過：** 三個 agent、`codebase-memory`、`api-anything`、`brand`、`slides`。
- **只用關鍵字掃描加讀相關段落：** 其餘使用者技能（含六個 `openspec-*`，它們是指向 `~/.agents/skills` 的連結）。
- **只做關鍵字掃描：** 外掛與帳號同步技能共 131 個檔案（僅回報，不提修改）。
- .env files, credential files, private keys, and a coding agent's settings and MCP files are outside this audit, so a prompt or model ID kept in one may not have been checked.

## 最重要的三件事
1. `banner-design` 和 `design` 指示模型呼叫**不存在的技能與腳本**（`ai-artist`、`ai-multimodal`、`chrome-devtools`、`assets-organizing`）。照做一定失敗。
2. `ui-ux-pro-max` 內文寫死「React Native 是本專案唯一技術」，和它自己宣稱的多框架支援矛盾，可能讓任何專案都被當成 React Native。
3. 外掛 `superpowers` 每次開場都注入高壓語氣（「1% 可能就絕對必須」），目前模型容易因此過度觸發技能、做多餘步驟。

各組數量：群組一（過時語氣）3；群組二（技能與設定）6；群組三、四沒有發現（專案內沒有 API 程式）。

This audit did not run your code or prompts, so it has not measured what any change does on your project. Test each change before you rely on it.

## 發現（依信心排序）

| # | 位置 | 原文 | 類型與原因 | 信心 | 動作 |
|---|---|---|---|---|---|
| 1 | `banner-design/SKILL.md:3,61-98,104-124,142` | `python3 .claude/skills/ai-artist/scripts/search.py` | 過時事實：這些技能在使用者層級和專案都不存在 | 高 | rewrite（見 diff） |
| 2 | `design/SKILL.md:134,142-143,219,228-232,313` | ``Uses `frontend-design`, `ai-artist`, `ai-multimodal`, `chrome-devtools` skills``；`/ck:ui-ux-pro-max` | 同上，另有不存在的指令名稱 | 高 | rewrite |
| 3 | `ui-ux-pro-max/SKILL.md:346` | `React Native (this project's only tech stack)` | 與同檔第 3 行及 `data/stacks/` 矛盾 | 高 | rewrite |
| 4 | `ui-ux-pro-max/SKILL.md:3` | `21 stacks` | `data/stacks/` 有 22 個（少列 JavaFX） | 高 | rewrite |
| 5 | `design/SKILL.md:60,67,69` | `**ALWAYS**`、`**IMPORTANT:**` | 加壓語氣，目前模型會過度套用（1a） | 中 | rewrite |
| 6 | `design-system/SKILL.md:179` | `**ALL slides MUST:**` | 同上 | 中 | rewrite |
| 7 | `codebase-memory/SKILL.md:3` | `Triggers on: explore the codebase, …`（十多個近義例句） | 觸發詞列舉（群組二） | 中 | rewrite |
| 8 | `design/SKILL.md:106,215`、`banner-design` | `gemini-3-pro-image-preview`、`gemini-3.1-pro-preview` | 寫死的預覽版模型名稱；和腳本一致，但我無法確認是否仍可用 | 低 | flag |
| 9 | `agents/codebase-memory*.md` | 三個代理的第二段幾乎相同 | 差別在查證嚴格度，是刻意分級 | 低 | flag（不建議改） |
| 10 | `openspec-*/SKILL.md` | `**IMPORTANT**: Do NOT proceed…` | 由 openspec 產生，手改會被 `openspec update` 蓋掉 | 低 | flag |

## 外掛（僅回報）

| 位置 | 內容 | 建議 |
|---|---|---|
| `superpowers/7.0.2/skills/using-superpowers/SKILL.md:11-20` | `ABSOLUTELY MUST`、`This is not negotiable`，每次工作階段都載入 | 高信心的過度加壓。介意的話可停用這個外掛 |
| `superpowers` 的 `brainstorming` 對 `ponytail` | 一個要求任何創作前必須先跑流程，一個要求能省就省，兩者都自動載入 | 互相拉扯，建議擇一 |
| `superpowers` 的 `systematic-debugging/SKILL.md:46` | `You MUST complete each phase` | 低信心，固定流程 |
| `pr-review-toolkit` 的 `code-reviewer`、`comment-analyzer`、`silent-failure-hunter` | `Be thorough …` | 中信心的通用打氣語 |

## 後續驗證
套用後，各挑一個實際任務試跑：做一張橫幅（第 1、2 項），在非 React Native 專案請它做 UI（第 3 項），問一個「誰呼叫這個函式」看技能是否仍會觸發（第 7 項）。

## 後續（套用紀錄）
- `prompt-audit.diff` 的修改已套用到五個 `SKILL.md`。
- 稽核沒掃到的參考文件 `design/references/social-photos-design.md` 另外修掉了失效引用（不在上面的 diff 內）。
- 尚未修改：`brand/scripts/extract-colors.cjs` 的註解與輸出訊息仍提到 `ai-multimodal`。
- 低信心項目與外掛沒有改動。修改後的效果尚未用實際任務驗證。
