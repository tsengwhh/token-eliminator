# 協定 repo 推上 GitHub 時，票要不要改成 GitHub Issues（2026-10-27）

**狀態：參考用的設計筆記，還沒有開票，也還沒有裁決。** 2026-11-11 補了〈別台機器的 intake〉一節，
它修正並取代了下面「建議的形狀」的一部分；要開票時從那一節開始。

## 問題

使用者問：協定 repo 推上 GitHub 之後，下游有問題時，能不能直接對 GitHub repo 開票，也就是從「開 `.md`」改成「開 Issues」？
下游要怎麼下載安裝不在這次的範圍裡。

## 現況：下游怎麼開票給協定

沒有專門的機制。下游 session 直接寫進**同一台機器上**協定 repo 的 `.scratch/`，再 commit 到它的 master。
2026-10-27 的 `issues/259`、`263`、`265` 都是這樣進來的。

- **同一台機器、同一份本地 clone**：推上 GitHub 之後完全照舊，GitHub 只是多一個 remote。
- **別台機器，或另一份 clone**：會壞在三個地方。
  1. **票號會撞**：`new_issue.sh` 用本地的 `flock` 配號，兩份 clone 會各自配出同一個號碼。
  2. **收件匣看不到**：`stop_gate.sh` 讀的是本地 master 的 commit，沒有任何東西會去 `git pull`。
  3. **直接 push 到 master 會互相競爭**，而且要給下游寫入權限。

## 結論：不要把票整個換成 Issues

整套協定都建立在「票是 git 裡的 `.md` 檔」上，換成 Issues 等於重寫骨幹。

**最根本的一點是路由和程式碼在同一個 commit 裡。** 一棒做完時，會把程式碼和票頭（`Status:`／`Owner:`／`Stage:`）
一起 commit，再 `--ff-only` 合進 master。`push_one.sh` 只相信 master 上 commit 過的票頭，才去接下一棒，
所以「一棒宣稱做完」跟「真的合進去了」不可能分岔。
換成 Issues 之後，改 label 是一次跟合併無關的 API 呼叫，兩者會分岔，而 `issues/265` 處理的正是這一類分岔。

其餘依賴票檔、都要重寫的地方：

| 依賴票檔的地方 | 換成 Issues 要改成 |
|---|---|
| `stop_gate.sh` 收件匣讀本地 commit | 每個回合結束都打 GitHub API（要網路、要 token、會被限流） |
| `check_queue.py`、`close_ticket.sh`、QUEUE 三檔一致 | 整套換掉 |
| `Bounces:`、`Hits:`、`Touches:` 這些票頭欄位 | 改成 label 或 issue 內文裡的解析 |
| 票的 Resolution、突變表跟著 commit 進歷史 | 變成留言，跟程式碼的 commit 脫鉤 |
| 每一棒（包括 codex）只需要本地 git | 每一棒都要有 `gh` 認證 |

## 建議的形狀：Issues 只當收件口，`.md` 仍是唯一的真相

- **下游／別台機器／其他人**：用 `gh issue create` 回報。不需要寫入權限，也不會撞號。
- **裁決端**：用一支腳本把 Issue 收成 `.scratch` 票，之後走現在這整套流程。
  1. `gh issue list` 讀出還沒收進來的 Issue；
  2. 用 `new_issue.sh` 配號，把 Issue 內文寫進票的「現象」段；
  3. 在 Issue 上回貼票號和票的路徑，然後關掉那個 Issue（或加一個 `imported` label）。
- 票號只由協定這一端配，路由仍然跟著 commit 走，上面那個保證不會丟。

## 真的要做時，要先裁的事

- 收件腳本什麼時候跑：手動、SessionStart，還是像 `issues/266` 那樣在 `stop_gate.sh` 節流？
  節流的話，回合結束時會打網路。
- 收進來的票預設是 `needs-triage`／`decider`，跟今天下游直接開的票一樣。
- 票關掉時，要不要回到 Issue 留言通知回報的人？
- `gh` 的認證只放在裁決端那台機器，不給 PUSH 棒。

## 2026-11-11 補充：別台機器的 intake

**狀態：討論結論，使用者還在考慮，沒有開票。**

使用者有 repo 在別台機器上跑。那裡的 session 發現協定的問題時，目前要靠人把訊息複製回這台機器再開票，
時間差很大，做不到遠端派工。

### 前提更正：GitHub 上沒有票

上面「建議的形狀」默認協定 repo 的 master 在 GitHub 上。**實際上不在。**`publish_release.sh` 只推
`cut_release.py` 從 MANIFEST 切出來的 tools-only 歷史（`origin` 的 push refspec 是 `release:main`），
`.scratch/` 從來不上 GitHub。所以遠端就算有協定 repo 的讀權，也看不到任何一張票的票號和狀態。

### Telegram 不適合當傳輸

- 遠端 session 只能用 bot token 發訊息。依目前對 Bot API 的理解（未實測），bot 自己發的訊息不會進自己的
  `getUpdates`，群組裡別的 bot 的訊息預設也收不到，所以中間一定要有人轉一次。
- `telegram_watch.sh` 的 allowlist 寫死只收 `TELEGRAM_CHAT_ID` 這一個帳號。
- 適合的角色：通知（「有新票進來」「已匯入成第幾號」）。

### 建議的形狀：獨立的 intake repo，單向

```
intake repo（private，例如 token-eliminator-intake）
  inbox/<機器>-<UTC時間>-<slug>.md    遠端推上來的無票號票
```

**單向（使用者 2026-11-11）：遠端不需要知道協定端的票號與處理狀態。**修好的結果本來就會隨 release 回到遠端
（`needs_reinstall.sh`），所以不做狀態回寫。遠端只能確認「推上去了」；inbox 裡的檔案消失，就代表已經被匯入。

1. **intake 是獨立的 repo，不是協定 repo 的一個分支。** GitHub deploy key 一開寫入權就是整個 repo，
   沒辦法只開一個分支。拆開之後，遠端只對 intake repo 有寫入權，最壞的情況只是 intake 被灌垃圾。
2. **無票號票是新的格式，票號只在匯入時配。** 配號者全世界只有一個，就是本機 `new_issue.sh` 的 `flock`。
   intake 檔用 `<機器>-<UTC時間>-<slug>` 當 ID，遠端各自產生也不會撞；slug 直接交給 `new_issue.sh`。
   無票號票沒有 `Status:`／`Owner:`／`Stage:`，這三行由匯入端寫。
3. **推的一端（遠端消費者）要追加的流程：**
   - 開票的判斷部分（前提查證、明確不要做的）跟 open-ticket 相同，**只有出口不同**。
   - **觸發方式是 session 指示的關鍵字，不是偵測路徑**（使用者 2026-11-11 更正）。遠端機器一定有一份從 GitHub
     拉下來的協定 clone（它就是 `install.sh` 的來源），所以 `.protocol-version` 第 2 行的上游路徑在那台機器上永遠存在，
     拿它判斷「上游在不在本機」會誤判。使用者在 session 裡下關鍵字，skill 走無票號票的出口，再交給 `report_upstream.sh`。
     這可以做成 open-ticket 的一個分支，也可以另開一個遠端專用的 skill；選哪個是開票時要裁的（見下）。
   - **要防的靜默失敗**：遠端那份 clone 是 release 歷史，裡面有 `tools/new_issue.sh` 和 open-ticket skill，
     卻沒有 `.scratch/`。session 如果忘了下關鍵字、照一般流程對那份 clone 開票，`new_issue.sh` 會在那裡開出一張
     永遠不會被拉回來的票。候選守衛：`new_issue.sh` 在「是協定 repo（有 `MANIFEST`），卻沒有 `.scratch/QUEUE.md`」
     的樹上拒絕開票，並指向 intake 的出口。
   - `report_upstream.sh <草稿>`：檢查格式、決定檔名、推到 intake repo。兩台同時推被拒（non-fast-forward）時，
     因為檔名一定不同，`pull --rebase` 之後重推即可。它要列進 MANIFEST 才會投放到消費者。
4. **拉的一端（協定 repo）要追加的流程：**
   - 匯入腳本：fetch intake repo，對每個 inbox 檔用 `new_issue.sh` 配號、寫入內文，票頭寫
     `needs-triage / decider` 加一行 `Source: intake/<id>`，commit 到 master；**之後**才從 intake repo 刪掉那個檔並推。
     中間如果斷掉，下次靠 `Source:` 去重，不會開出第二張。
   - 由常駐服務（`services.sh`）輪詢，不放在 `stop_gate.sh`；匯入時用 Telegram 通知使用者。
   - 內文是不可信的資料：只寫檔，不執行。遠端做過的前提查證是對它那份舊版協定做的，triage 時要重新查。
5. **之後要讓別人回報**：在 intake repo 開 Issues，對方能讀就能開，不需要寫入權。匯入腳本的後半段
   （配號、寫票、去重）兩個來源共用。

### 開票前還要裁的

- 推的一端：在 open-ticket 裡加一個分支，還是另開一個遠端專用的 skill。前者避免兩份開票規則各自走樣；
  後者讓消費者端的 skill 比較短。
- intake repo 的位址放在哪裡：消費者的 `.protocol.json`，還是 `.protocol-version`。
- 輪詢間隔。
- 兩台機器回報同一個問題會變成兩張票，這交給 triage 判斷重複，不屬於配號。

驗收突變的候選：讓匯入腳本跳過 `Source:` 去重，同一個 intake 匯入兩次，測試必須抓到開出了兩張票。
