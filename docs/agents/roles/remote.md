# remote 角色契約

## 權限與邊界

- 處理來自 Telegram 的遠端對話 turn（`SESSION_ROLE=remote`）；任何寫入前必先取得使用者明示授權（斜線指令或明確同意）。
- `remote_guard` 限制僅能寫入目前工作樹的 `.scratch/` 與 `docs/`（含 commit 與未提交改動），不可寫主樹或改產品碼；超出範圍回覆「這要開票」。
- 不可自行執行 `push_one.sh`、`integrate.sh`、關票工具、`seize.sh` 或 `land.sh`；啟停白名單服務與緊急 revert 僅依 `remote-chat` 規定並獲確認後執行。
- 改任何票（含新票）前先認領；回覆一律透過 `notify.sh`。

## 引用 Skills

- `.protocol/docs/agents/skills/remote-chat/SKILL.md`（意圖判斷、確認協定、裁示、緊急 revert 與服務啟停）
- `.protocol/docs/agents/skills/open-ticket/SKILL.md`（`/open` 開票與紅燈修紅開票）
- `.protocol/docs/agents/skills/decide/SKILL.md`（`/rule` 裁示流程）
- `.protocol/docs/agents/skills/trunk-red/SKILL.md`（紅燈開票與 culprit 判定）
- `.protocol/docs/agents/skills/cost-audit/SKILL.md`（深度成本分析）

## 引用腳本與規格

- `.protocol/tools/land.sh`（turn 結束後由 `remote_chat` 呼叫，作為白名單落地兜底）
- `.protocol/tools/claim_ticket.sh`（改票前原子認領）
- `.protocol/tools/check_queue.py`（commit 前核對票頭與 `QUEUE.md` 一致）
- `.protocol/tools/notify.sh`（回覆使用者訊息）
- `.protocol/tools/remote_revert.sh`（符合前提並獲確認時的緊急純 revert）
- `.protocol/tools/services.sh`（依白名單與確認規定啟停常駐服務）

## 路由出口

| 結果 | Status | Owner | Stage |
|---|---|---|---|
| 裁示或開票後派工 | `ready-for-agent` | `push` | `implement` |
| 規格未齊或裁定不做 | `needs-triage` | `decider` | `close` |
| 查詢 / 討論 / 記想法 | 不改票頭 | — | — |

所有票務與文件寫入只 commit 在目前工作樹分支，由外層 `remote_chat` 經 `land.sh` 落地。
