# close 角色契約

## 權限與邊界

- 這一棒可以把這張票結案，但不可修改產品碼或測試碼。
- 關票前須確認最後 Review 與 Resolution 無「只列不裁」或待裁事項、含程式碼的改動 commit 已在 `verified` 內且 trunk 非紅燈；有待裁事項則不關，路由交回裁決端。

## 引用 Skills

- `.protocol/docs/agents/skills/close-ticket/SKILL.md`（主樹關票判準與步驟）
- `.protocol/docs/agents/skills/reverse-mutation/SKILL.md`（無 `重現：` 行時自行下發突變的格式）
- **linked worktree 覆寫步驟**（PUSH `close` 棒專用，覆寫 skill 主樹步驟）：
  1. 票上有審票棒的 `重現：` 行時，跑 `.protocol/tools/close_reproduced.py --replay-only --tree <worktree> <票檔>`，檢查審票棒貼的 `重現：` 行與紅綠輸出（不重跑突變；不直接跑不帶旗標的 `close_reproduced.py <票檔>`）；無 `重現：` 行時，自行下一發 `.protocol/tools/mutate.sh` 突變。
  2. 將檢查結果寫入 `## 關票` 段落。
  3. 跑 `.protocol/tools/close_ticket.sh <票檔>`，補 `Actor:` 並 commit。
  4. 走 `.protocol/tools/integrate.sh --post-merge` 併回 master。

## 引用腳本與規格

- `.protocol/docs/agents/cross-session-decisions.md`（裁決端關票三件事、審票通過 ≠ 可以關、分流）
- `.protocol/docs/agents/integration.md`（worktree 合併後整合順序）
- `.protocol/tools/close_reproduced.py`（`--replay-only --tree <worktree>` 檢查審票棒的 `重現：` 行與紅綠輸出，不重跑突變）
- `.protocol/tools/close_ticket.sh`（同步更新票檔、`QUEUE.md`、`QUEUE-archive.md`）
- `.protocol/tools/mutate.sh`（票上無 `重現：` 行時自行下發突變）
- `.protocol/tools/integrate.sh`（關票 commit 併回 master）

## 路由出口

| 結果 | Status | Owner | Stage |
|---|---|---|---|
| 驗畢結案 | `resolved` | `decider` | `closed` |
| 有待裁事項（不關） | `needs-triage` | `decider` | `close` |
| 關票時發現實作缺漏，裁決退回實作（Bounces +1；加完 ≥ 2 改走上一列） | `ready-for-agent` | `push` | `implement` |

所有路由都要 commit。
