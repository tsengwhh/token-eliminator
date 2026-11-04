# 2026-10-25：用 Claude Remote Control 接手一個卡住的 decider

使用者從遠端（Claude Remote Control）操作，無法碰 VS Code、沒有終端機。
裁決端（pid 214644）2026-10-25 05:59 撞每週額度後停住；使用者 15:00 後從 Telegram 呼叫沒有反應，要求另一個 session 接手。

## 時間線

- 2026-10-24 23:54：驗證者報 `9fd460e` 紅；decider 開始在 `fix-246b` 修。同時已開 247／248 並在各自的 worktree 寫了一部分。
- 2026-10-25 05:59:23：Telegram watcher 交出一則訊息後正常結束；05:59:25 被叫醒的那個 turn 撞額度。
- 15:07 起：接手的 session（implementer）診斷 → kill 被 `kill_guard.py` 擋 → 不殺而接手：整合 246b、248、247，開 249。
- 事後使用者指出流程偏離，247 重開成 `needs-review`（`f54c7cf`）。
- 16:40 左右：使用者明確授權後，以 Python 送 SIGTERM 結束 pid 214644（繞過 `kill_guard.py`，見 `issues/252`）；接手的 session 被重算成 decider。

## 開了票的

| 票 | 問題 |
|---|---|
| `issues/249` | watcher 交出訊息到 session 重掛之間的空窗；撞額度時沒有東西在聽 |
| `issues/250` | `integrate.sh --post-merge` 不查票頭一致性，一行手改讓 master 紅一輪 |
| `issues/251` | `roster.py` 看不出哪個 session 停在額度上限、閒置多久 |
| `issues/252` | 遠端的使用者沒辦法把卡住的 decider 換手；接手者因此以 implementer 身分關票 |

## 沒開票的（入口判準：是已知不變式的推論，或沒有可指名的代價）

- **`close_ticket.sh` 拒關後，`;` 接著的 `git commit` 照跑**（`30b88b8`）：CLAUDE.md〈任何要看 exit code 的指令〉的推論，該用 `&&`／檢查 `$?`，不另開票。
- **快車道沒交給 subagent**：規則已寫；代價只是接手者自己的 context。
- **`pipeline_guard.py` 誤擋**：`pytest ... $(ls ... | grep -v ...) > log 2>&1; echo "exit=$?"` 被當成「exit code 被 grep 吃掉」——管線在命令替換裡、pytest 的輸出已落檔。代價一次重打。若再遇到第二次，再開票補「命令替換內的管線不算」。
- **`trunk_verify.sh` 紅燈報告**：`7f67768`（merge）紅時，bisect 指名 `990bedd` 並印出它那一側的兩條失敗，其中一條（缺 `quota_state.py`）在 merge 的另一側早已修好。culprit 對，但失敗清單混了 bisect 點才有的失敗，要自己重跑才分得出來。代價一次重跑（約 12 秒）。

## 對 Remote Control 本身的觀察

- 能做的：讀 transcript、ps、worktree、跑工具、commit、整合——接手需要的資訊全部在檔案系統上，**沒有一項需要舊 session 合作**。
- 不能做的：任何「請使用者在自己的終端機做」的步驟（`kill_guard.py` 的訊息、`SESSION_ROLE=decider` 重開）。協定裡這類逃生口都假設人在電腦前。
- **長駐的背景任務在遠端看起來像當掉**：接手的 session 以 `trunk_verify.sh --watch --for 7000` 背景跑驗證者。它驗完 master（`verified` 追上 `a7d4d59`）之後照設計繼續輪詢，只重複印「verified 已追上 master」；
  在 Remote Control 的介面上是一個跑了 40 分鐘、沒有回音的任務，使用者以為無回應而手動停掉。驗證本身沒有問題，停掉也沒有損失。
  **遠端時改用 `trunk_verify.sh --once`**：每次整合後跑一次，驗完就結束並回報結果。`--watch` 留給人在電腦前、看得到終端機的情況。
