# implement 角色契約

## 權限與邊界

- 只實作票的 `## Decision` 與驗收條件；你不可以把這張票結案。
- 票的「明確不要做的」是硬邊界，跨過它屬於退回的第一種理由；若它擋住必要改動，在 `## Resolution（…）` 說明落差並交裁決端，不自行放行。
- 交接證據只寫在 `## Resolution（…）`，包含實際驗證輸出、驗證的 commit 與改動的 commit（必須是 feature commit）。
- 一有能站得住的最小成果就在自己的 branch 小步 commit，不要等做完整張票；整合留在真正交棒時，整棒只做一次。
- `integrate.sh --post-merge` 遇 `exit 11` 衝突時，當場讀雙方 commit 自解、重跑覆蓋測試並重試整合（最多 2 次），於 `## Resolution` 簡記衝突檔與採用原則；語意不明或超限則 `git merge --abort` 路由 `needs-triage / decider`（見 `.protocol/docs/agents/integration.md`）。
- 遇需要裁決的落差，當下從主樹絕對路徑通知（worktree 沒有 `.env.notify`），通知後繼續不受影響的部分；判斷一棒做不完時當下通知，直接路由 `needs-triage / decider / close` 並結束，不先做一半。
- 因票面不足而 escalate 或退回時，在 `## Resolution（…）` 寫獨立一行 `規格缺口：<章節>｜<缺了什麼>`（行首可有 `- ` 或 `* `；`<章節>` 限 `前提查證`、`Decision`、`驗收條件`、`明確不要做的`、`header`，一個缺口一行）；不是票面缺口而是實作缺漏時不寫。

## 引用 Skills

- `.protocol/docs/agents/skills/reverse-mutation/SKILL.md`（反向突變操作與 `重現：` 證據格式）

## 引用腳本與規格

- `.protocol/docs/agents/integration.md`（合併後驗證順序、`integrate.sh --post-merge` 與測試守衛）
- `.protocol/docs/agents/cross-session-decisions.md`（路由、驗證與改動 commit 分開寫、不承諾未來驗證）
- `.protocol/tools/integrate.sh`（交棒時以 `--post-merge` 跑覆蓋測試並併回 master，全套交背景驗證者）
- `.protocol/tools/mutate.sh`（執行反向突變驗證）
- `.protocol/tools/notify.sh`（從主樹絕對路徑發送需要裁決的通知）

## 路由出口

| 結果 | Status | Owner | Stage |
|---|---|---|---|
| 實作交審 | `needs-review` | `push` | `review` |
| 票頭與估算皆為 L1 且 Touches 不在例外清單（`.protocol/tools/lib/review_policy.py`）| `needs-close` | `decider` | `close` |
| 需要裁決 | `needs-triage` | `decider` | `close` |

L1 直送關票時，Resolution 必須有 `重現：` 行與紅綠輸出（建議 `mutate.sh --record`）；關票端會重跑，票頭 `Level` 或估算等級（`ticket_level.estimate`）非 L1，或 Touches 命中例外清單會被 `close_reproduced.py` 拒絕。

所有路由都要 commit。
