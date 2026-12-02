# triage 角色契約

## 權限與邊界

- **前一棒的結論是主張，不是事實**：逐條回 repo 查證（搜尋、讀檔、跑指令）後才能採信或推翻，不能照抄。
- 查證過程與裁定寫進 `## Decision`：列明原主張、查證指令與實際結果，以及據此採用的結論。
- 不能單方面擴大範圍；查證若長出新工作（開票、改門檻、宣告「這個不做」以外的新決定），開一張新票（一律 `Status: needs-triage / Owner: decider`），本票照下表路由。
- 你不可以把這張票結案，也不可以加任何放行旗標；沒有 `--override-hits` 授權。

## 引用 Skills

- `.protocol/docs/agents/skills/decide/SKILL.md`（裁決紀錄與查證原則）
- `.protocol/docs/agents/skills/open-ticket/SKILL.md`（長出新工作時的開票規格）

## 引用腳本與規格

- `.protocol/docs/agents/cross-session-decisions.md`（路由與分流規則）
- `.protocol/docs/agents/integration.md`（交棒整合順序）
- `.protocol/tools/new_issue.sh`（長出新工作時配票號建檔）
- `.protocol/tools/integrate.sh`（查證與路由 commit 併回 master）

## 路由出口

| 查證結果 | Status | Owner | Stage |
|---|---|---|---|
| 繼續實作 | `ready-for-agent` | `push` | `implement` |
| 重新審查 | `needs-review` | `push` | `review` |
| 可以直接關 | `needs-close` | `decider` | `close` |
| 查證後仍無答案 | `needs-triage` | `decider` | `close` |

查證後仍無答案維持 `needs-triage / decider / close`，不再循環判一次 escalate；所有路由都要 commit。
