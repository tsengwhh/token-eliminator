# 2026-11-14：Telegram 入口從「裁決專用」改成「遠端對話」的方案（待使用者裁）

使用者 2026-11-14 提出：Telegram 的提問跟裁決 turn 共用會互相影響；只能參與裁決，自由度太低；
要能從遠端開票、聽取臨時想法、做設計分析評估。

## 現況（master 07b825b3 查的）

- `telegram_watch.sh --follow`（services.sh 的 `telegram`）把訊息寫進 `$XDG_RUNTIME_DIR/claude-telegram-pending`。
- **唯一的消費者是 `decider_loop.py:take_telegram()`**，它把訊息包成事件，交給 `decider_turn.sh`
  起一個 headless 的 **decider** turn，邊界是 `TELEGRAM_BOUNDARY`：狀態查詢、D0／D1 查表、對指名票的裁示；
  其餘（新工作、設計、取捨）一律回「已記下，等互動 session」並 append 到 QUEUE.md。
- 目前 runtime 的事件目錄裡已累積 102 個 `telegram-*` 事件：這是用量很高的入口。

## 互相影響的三個機制

1. **同一個迴圈、序列執行**：`run_round()` 先 `take_telegram()` 再處理 trunk 紅、D1 收件匣。
   一個 Telegram turn（牆鐘上限 900 s）會擋住後面的裁決；反過來，裁決 turn 跑的時候 Telegram 也在排隊。
2. **租約在互動 session 手上時，Telegram 完全沒人收**：`run_round()` 看到 holder 就直接 return，
   根本走不到 `take_telegram()`。互動裁決端開著的時候，從手機傳的訊息會一直放在 pending 檔。
3. **每則訊息都是全新的 headless session**：沒有對話記憶，所以「聽想法 → 追問 → 收斂成票」做不到；
   而且它以 decider 身分跑，聊天內容和裁決權限混在一起。

## 方案：拆成獨立的「遠端對話」通道

### A. 獨立的服務與角色（解掉 1、2）

- 新增服務 `remote_chat`（加進 `services.sh` 的 `ALL_SERVICES`），由它消費 pending 檔；
  `decider_loop` 不再碰 Telegram。兩條迴圈各自有鎖、可以同時跑。
- 新角色 `SESSION_ROLE=remote`（或沿用 implementer 再加限制，見決策點 2）。
  **不持有、不檢查 decider 租約**，所以互動裁決端開著時照樣收訊息。
- 一次只跑一個對話 turn；turn 進行中收到的訊息排進下一個 turn，一次給。
  收到訊息立刻回一行「收到，處理中（排在第 N）」，讓手機端知道沒掉。

### B. 有記憶的對話（解掉 3）

- 用 `claude -p --resume <session-id>` 延續同一個 session；session id 存在 state 檔。
- `/new` 開新對話；閒置超過 N 小時（建議 6）自動開新的，避免 context 一路變貴。
- 每次換新對話前，把未收斂的想法摘要寫進 `.scratch/remote-notes/<日期>.md`，跨對話不丟。

### C. 意圖用前綴分流，預設是「討論」

| 前綴 | 做什麼 | 會寫入什麼 |
|---|---|---|
| （無）| 討論、問答、設計分析評估 | 不寫入；需要動手時提議，等使用者回「Y」 |
| `/idea` | 記下臨時想法，附初步評估 | `.scratch/remote-notes/` |
| `/open` | 照 skill `open-ticket` 開票；規格不齊就回問，齊了才給 `ready-for-agent` | 新票 + QUEUE.md |
| `/rule <票號> <裁示>` | 現行的 b 規則（裁示寫成 Decision 並路由） | 該票 |
| `/status` | board 摘要 | 不寫入 |
| `/new` | 換新對話 | state 檔 |

裁示仍可不加前綴：訊息開頭是票號且該票在 ready-for-human／needs-triage／needs-info 時，照現行 b 規則處理。

### D. 權限邊界要由機制擋，不是寫在提示詞

- remote 角色**只能寫 `.scratch/` 和 `docs/`**，不能改 `tools/`、`tests/`
  （程式碼變更一律開票，見記憶〈程式碼變更一律開票〉）。用現有的 main-tree guard hook 依角色擋。
- 不派棒、不整合、不關票、不 kill：這些仍屬 decider_loop／push_driver。
- 對主樹的 commit 要快進快出；和 decider_loop 同時 commit 時，兩邊共用一把短鎖（git index 撞鎖時重試一次）。

### E. 回覆的形式

- 一律走 `notify.sh`；超過 Telegram 單則上限時分段。
- 長的設計分析：手機上給結論與選項，全文寫進 `.scratch/remote-notes/`，訊息附路徑。

## 待使用者裁的決策點

1. **對話記憶**：用 `--resume` 延續（推薦），還是維持一則一個 session、只靠 notes 檔串起來？
2. **角色**：新增 `remote` 角色（推薦，hook 可依角色擋寫入範圍），還是沿用 implementer？
3. **預設模式**：無前綴＝討論、不寫入（推薦），還是無前綴＝現行裁決行為？
4. **模型與額度**：對話 turn 照 `decider_select` 依額度挑 claude／codex，還是固定 claude（對話品質較穩）？

## 建議的切票（裁完再開）

1. `remote_chat` 服務 + 從 `decider_loop` 移除 `take_telegram()`（含「租約在手時也收得到」的測試）。
2. `--resume` 對話延續 + `/new` + 閒置換新 + notes 摘要。
3. 前綴分流與 `/open`、`/idea`。
4. remote 角色的寫入範圍守衛。

票 1 單獨就能解掉「互相影響」；票 2–4 才是「自由度」。

## 裁決（使用者，2026-11-14）

- 「核可，可照建議執行」：四個決策點都照建議值（`--resume` 延續、新增 `remote` 角色、無前綴＝討論、固定 claude）。
- 追加：前綴之外配一個 skill，讓自然語言也能執行，**執行前確認意圖**（前綴本身算明示，見 487 Decision 1）。
- 「這四張票開完先不派」：485–488 開成 `ready-for-human / decider / parked`，放行由使用者決定。
