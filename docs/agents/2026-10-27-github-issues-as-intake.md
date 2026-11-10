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

### 建議的形狀：獨立的 intake repo

```
intake repo（private，例如 token-eliminator-intake）
  inbox/<機器>-<UTC時間>-<slug>.md    遠端推上來的票文（不帶票號）
  status/<機器>-<UTC時間>-<slug>.txt  協定端寫回的狀態投影
```

1. **intake 是獨立的 repo，不是協定 repo 的一個分支。** GitHub deploy key 一開寫入權就是整個 repo，
   沒辦法只開一個分支。拆開之後，遠端對 intake repo 可寫，對協定 repo 唯讀，最壞的情況只是 intake 被灌垃圾。
2. **票號只在匯入時配。** 配號者全世界只有一個，就是本機 `new_issue.sh` 的 `flock`。intake 檔用
   `<機器>-<UTC時間>-<slug>` 當 ID，遠端各自產生也不會撞；slug 直接交給 `new_issue.sh`。
3. **票頭多一行 `Source: intake/<id>`。** 匯入器靠這行判斷已經匯過，重跑也只會開一張。
4. **匯入一律落成 `needs-triage / decider`。** 內文是不可信的資料：只寫檔，不執行。遠端做過的前提查證是對它那份
   舊版協定做的，triage 時要重新查。
5. **狀態由協定端投影回 intake repo。** 匯入時把 `inbox/<id>.md` 移到 `status/<id>.txt`，寫上
   `Ticket: issues/NNN` 和當下的三行票頭；之後由常駐服務（`services.sh`），不是 `stop_gate.sh`，掃 master 上所有帶
   `Source: intake/` 的票，票頭變了才更新、才推；關票時加一行 Resolution 摘要，然後停止追蹤。
   這份投影跟 QUEUE.md 一樣是衍生物，真相仍然是 master 上的 `.md`。
6. **遠端工具**：`report_upstream.sh` 負責送出；`--status` 先 fetch，再列出 `status/<本機名>-*`，
   本地不必記交過哪些票。兩台同時推被拒（non-fast-forward）時，因為檔名一定不同，`pull --rebase` 之後重推即可。
   open-ticket skill 要能判斷上游在不在本機：`.protocol-version` 第 2 行的路徑不存在，就走這條路。
7. **之後要讓別人回報**：在 intake repo 開 Issues，對方能讀就能開，不需要寫入權。匯入器的後半段
   （配號、寫票、去重、投影）兩個來源共用。

### 開票前還要裁的

- 投影要放多少：只放三行票頭加標題，還是連 Resolution 都放。`.scratch/` 至今沒有離開過這台機器。
- 輪詢間隔，也就是遠端看到狀態的延遲。
- 兩台機器回報同一個問題會變成兩張票，這交給 triage 判斷重複，不屬於配號。

驗收突變的候選：讓匯入器跳過 `Source:` 去重，同一個 intake 匯入兩次，測試必須抓到開出了兩張票。
