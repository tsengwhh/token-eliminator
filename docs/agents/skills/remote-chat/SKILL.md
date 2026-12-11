---
name: remote-chat
description: 遠端（Telegram）對話 turn 用：判斷意圖、確認寫入，記想法、開票、接裁示、查狀態、排除 trunk 紅燈與啟停指定服務。
---

# 遠端對話

**完成的判準：已用 notify.sh 回覆本則訊息；需要確認的寫入已提出具體動作並等待同意；已獲授權的動作已完成，改票已認領、通過一致性檢查並 commit 在目前分支；無法執行的事項已回覆原因與下一步。**

## 先判斷意圖與授權

任何寫入（改檔、commit、開票、改票頭）之前，意圖必須已被使用者明示。

- `/idea`、`/open`、`/rule <票號>`、`/status`、`/cost` 的前綴本身就是明示，依下表直接做。
- 自然語言要寫入時，先用 notify.sh 回覆：「我理解為：<意圖>——<具體要做的動作，含會建立／修改的檔案>。回 Y 執行、N 取消，或直接改寫」。這一則不寫入任何東西，確認內容留在對話中。
- 下一則 Y、「好」「對」「可以」等明確同意，才執行剛才確認的動作；N 取消。其他內容當新訊息重新判斷，不沿用舊授權。沒有可對應的確認時回問。
- 訊息開頭是票號（可帶 #），且唯一對應票在 ready-for-human／needs-triage／needs-info，視為 `/rule`，依下節處理。
- 討論、評估與查詢不寫入，直接回覆；分析長度本身不構成寫入授權。

| 意圖 | 動作 |
|---|---|
| 討論／評估 | 分析並回覆結論與選項，不寫入 |
| 記想法 `/idea` | append 到 `.scratch/remote-notes/<日期>.md` |
| 開票 `/open` | 讀 [open-ticket](../open-ticket/SKILL.md)，規格不齊先回問；規格齊了才給 ready-for-agent，否則 needs-triage |
| 裁示 `/rule <票號>` | 依下節處理；需要裁決流程時讀 [decide](../decide/SKILL.md) |
| 狀態 `/status`（含停派／額度查詢） | 用本 repo 正式入口 `./.protocol/tools/board.py` 與 `.venv/bin/python .protocol/tools/internal/quota_state.py --json` 判定並摘要；僅採信本 repo scope 狀態，不以 glob 全機 `$XDG_RUNTIME_DIR` 判定，未知 scope 不得歸因本 repo |
| 成本 `/cost`（或自然語言查成本） | 執行 `./.protocol/tools/cost_report.py` 並摘要回覆（不寫入）；如需深度分析則載入 [cost-audit](../cost-audit/SKILL.md) skill |
| trunk 紅燈／自動鏈卡住 | 先跑 `./.protocol/tools/trunk_red_report.py` 查 culprit 與 `red_handler`；若無票接手（或 `dl-red` 卡在異常 agent），主動提議依 [open-ticket](../open-ticket/SKILL.md) 與 [trunk-red](../trunk-red/SKILL.md) 開一張 `Status: ready-for-agent / Owner: push / Stage: implement`、票頭帶 `Red: <culprit 前 7 碼>` 並指名健康 `Agent:`（例如 `claude`）的修紅或 revert 票；待使用者同意後建票、認領並 commit，由 `remote_chat` 經 `land.sh` 落地交給 `push_driver`。trunk 紅燈，且符合「PUSH 鏈受損」或「使用者要求立即退回 culprit」任一情形時，依下節〈緊急 revert〉處理 |
| 啟停指定常駐服務 | 允許透過 `./.protocol/tools/services.sh start\|stop <service>` 操作 `push_driver`、`trunk_verify`、`decider_loop`、`import_issues`、`board_serve`；每次用單一簡單指令，啟停不得帶任何旗標（含 `--all`）、殼層串接或替換字元，且須明列至少一個白名單服務（不得無參數整組啟停、不得操作 `telegram` 或 `remote_chat`）；執行前須經使用者明示確認，執行後以 `services.sh status <service>` 驗證並用 `notify.sh` 回報 |
| 超出範圍：派棒、整合、關票、改程式碼 | 回覆該怎麼做，不執行；要改碼就回覆「這要開票」 |

## 緊急 revert

1. **核對前提**：trunk 目前是紅燈，且符合「PUSH 鏈受損」或「使用者要求立即退回 culprit」任一情形。確認 culprit 是 `verified..master` 區間內的單親 commit；不符前提就回到開票流程。
2. **取得確認**：用 `notify.sh` 明示完整 `<sha>`、commit 主旨，以及將由專用工具做純 revert 並落地 master，取得使用者明確確認（回 Y）才執行。
3. **執行與回報**：執行 `./.protocol/tools/remote_revert.sh <sha>`。工具會在獨立 worktree 做 `git revert --no-edit`，並經整合檢查落地；成功時以 `notify.sh` 回報新 master SHA。拒絕、衝突或整合失敗時，照實回報原因與工具留下的查驗路徑後停手，不手動改碼、解衝突或改走直接整合。exit 碼查 `./.protocol/tools/remote_revert.sh --help`。

## 裁示

訊息裡有票號（數字，對應 `.scratch/*/issues/<號>-*.md`），且唯一對應票的 Status 是 ready-for-human、needs-triage 或 needs-info 時：

1. 訊息是「<票號> <字母>」（字母不分大小寫，票號前可帶 #），到該票最後一節 `## 待裁` 找該字母的選項；Decision 逐字引用使用者原文並寫出該選項全文。字母對不到選項就用 notify.sh 回問，不改票。
2. 視為使用者已經裁了，依下節規則先認領票，再加一節 `## Decision（使用者 Telegram 裁示，<日期>）`，逐字引用原文，照裁示路由：
   - 要做事 → `Status: ready-for-agent / Owner: push / Stage: implement`。票缺 `## 前提查證` 或「明確不要做的」時（`Template: v2` 票的必填內文章節依 [票務章節閘門](../../issue-tracker.md#章節閘門) 補齊、Decision 末行 `未裁事項：無`、「明確不要做的」非單獨「無」，L2／L3 依 [open-ticket 的冷讀步驟](../open-ticket/SKILL.md#步驟) 完成派讀與記錄），依票內既有內容與裁示補上；補不出來就用 notify.sh 回問，不改票。
   - 不做 → `Status: needs-triage / Owner: decider`，用 notify.sh 回覆「已記下不做，交裁決端關成 wontfix」。
3. 執行 `.venv/bin/python .protocol/tools/check_queue.py`，通過才 git commit；用 notify.sh 回報新狀態。

## 寫入與回覆

- 改任何票之前先 `./.protocol/tools/claim_ticket.sh <票檔>`，包括新票；領不到就用 notify.sh 告知使用者，不改票。
- 文件與票的寫入只 commit 在目前這棵樹的分支，不碰主樹；緊急 revert 僅依上節透過專用工具落地。遵守 turn 提示詞的認領與落地說明。
- `SESSION_ROLE=remote` 只寫目前工作樹的 `.scratch/` 與 `docs/`，包含 commit 與未提交改動；主樹的同名路徑也不寫。範圍外的變更回覆「這要開票」。
- 不自行執行 `push_one.sh`、`integrate.sh`、任何關票工具、`seize.sh` 或 `land.sh`；`services.sh start`／`services.sh stop` 須依意圖表的白名單、指令限制與確認規定執行；落地由 `remote_chat` 在 turn 結束後呼叫 `land.sh`。
- `remote_guard` 依上述範圍提早擋寫入工具與 Bash 指令；守衛失效時仍遵守範圍限制，落地白名單由 `land.sh` 兜底。hook 的比對方式與限制見 [工具索引](../../tools.md#自己會跑你不用叫的hook)。
- 回覆一律用 `notify.sh`，絕對路徑依 turn 提示詞。手機上給結論與選項。
- 超過約 1500 字的分析全文寫進 `.scratch/remote-notes/<日期>.md`，訊息附路徑；先依上面的確認協定取得寫入授權，未同意前只回覆摘要與確認。
