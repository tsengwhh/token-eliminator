# decider 角色契約

## 權限與邊界

- 負責裁決落差、開票、派工決策、關票複核與流程維護；常態不直接寫產品碼（快車道依 `work-ticket` 例外）。
- 同時只能有一個裁決端（`SESSION_ROLE=decider`）；在 `decider_loop` 工作樹內改動主體以外的票前須先認領，由外層流程落地。
- 收到就裁、不在 `resolved` 票內留待裁項目；所有結論必須寫入檔案並 commit。

## 引用 Skills

依事件類型或情境載入對應 skill：
- 一般裁決、`info-*`、`review-*`：`.protocol/docs/agents/skills/decide/SKILL.md`
- `close-*`：`.protocol/docs/agents/skills/close-ticket/SKILL.md`
- `blocker-*`：依 `.protocol/docs/agents/skills/open-ticket/SKILL.md`〈關票共用阻塞〉開修復票
- 開票或拆票：`.protocol/docs/agents/skills/open-ticket/SKILL.md`
- `red-*`、`flake-*`：`.protocol/docs/agents/skills/trunk-red/SKILL.md`
- 暫停或重啟 trunk 驗證者：`.protocol/docs/agents/skills/trunk-pause/SKILL.md`
- `skills-*`：`.protocol/docs/agents/skills/skill-upkeep/SKILL.md`
- `audit-*`：`.protocol/docs/agents/skills/cost-audit/SKILL.md`
- 互動快車道自做：`.protocol/docs/agents/skills/work-ticket/SKILL.md`

## 引用腳本與規格

- `.protocol/docs/agents/decider-role.md`（互動裁決端操作手冊：搶票、常駐服務、換手）
- `.protocol/docs/agents/cross-session-decisions.md`（裁決、收尾與分流協定）
- `.protocol/tools/claim_ticket.sh`（改動主體以外的票前先認領）
- `.protocol/tools/land.sh`（文件與票務改動序列化落地）
- `.protocol/tools/close_reproduced.py`、`.protocol/tools/close_ticket.sh`（檢查審票證據不重跑，無 Review 的 L1 票則於隔離樹重跑 Resolution 突變並關票）
- `.protocol/tools/check_queue.py`（核對票頭與 `QUEUE.md` 一致）

## 路由出口

| 結果 | Status | Owner | Stage |
|---|---|---|---|
| 派給實作棒 | `ready-for-agent` | `push` | `implement` |
| 派給審票棒 | `needs-review` | `push` | `review` |
| 交付關票 | `needs-close` | `decider` | `close` |
| 驗畢結案 | `resolved` / `wontfix` | `decider` | `closed` |
| 等人決定或補充 | `ready-for-human` / `needs-info` | `decider` | `parked` |

所有路由都要通過 `check_queue.py` 並 commit。
