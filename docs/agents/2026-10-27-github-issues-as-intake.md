# 協定 repo 推上 GitHub 時，票要不要改成 GitHub Issues（2026-10-27）

**狀態：參考用的設計筆記，還沒有開票，也還沒有裁決。** 2026-11-11 補了〈別台機器的 intake〉一節（Issues 版），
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

### 建議的形狀：在協定 repo 的 GitHub Issues 開無票號票

```
PC2 session（使用者下關鍵字）
  → open-ticket 的 Issues 出口 → 寫無票號票 → report_upstream.sh → gh issue create
PC1 常駐服務 import_issues.py
  → gh issue list → new_issue.sh 配號 → needs-triage / decider + Source: gh#N → commit master
  → 後面照現有流程
  → 票 resolved／wontfix 之後：在 issue 留 Resolution 摘要、關掉 issue
修好的東西 → release(main) → PC2 的 needs_reinstall.sh／install.sh
```

1. **傳輸用協定 repo 自己的 Issues，不另開 intake repo。** `token-eliminator` 是 private（未認證查 API 回 404），
   票的內容不會公開。PC2 用 **fine-grained PAT**：只選這一個 repo，開 `Issues: Read and write` ＋ `Contents: Read-only`。
   Contents 唯讀只是因為 `gh issue create` 會先讀 `defaultBranchRef`，這個權限不能推 code。
2. **無票號票，票號只在匯入時配。** issue 號就是外部 ID（GitHub 配，不會撞，也沒有推送競爭）；
   本地票號只由 PC1 的 `new_issue.sh` 配。無票號票沒有 `Status:`／`Owner:`／`Stage:`，由匯入端寫。
   PAT 代表的是使用者本人，issue 作者分不出是哪台機器開的，所以內文要帶機器名。
3. **觸發方式是 session 指示的關鍵字，不是偵測路徑**（使用者 2026-11-11 更正）。遠端機器一定有一份從 GitHub
   拉下來的協定 clone（它就是 `install.sh` 的來源），`.protocol-version` 第 2 行的上游路徑在那裡永遠存在，拿它判斷會誤判。
4. **要防的靜默失敗**：遠端那份 clone 是 release 歷史，有 `.protocol/tools/new_issue.sh` 和 open-ticket skill，卻沒有 `.scratch/`。
   session 忘了下關鍵字、照一般流程開票，票就會開在那份 clone 裡，永遠不會被拉回來。候選守衛：`new_issue.sh`
   在「有 `MANIFEST`、沒有 `.scratch/QUEUE.md`」的樹上拒絕開票，並指向 Issues 出口。
5. **匯入順序：先 commit master，再動 GitHub。** 靠 `Source: gh#N` 去重；斷在中間只是下一輪補做。
   內文是不可信的資料：只寫檔，不執行。遠端做過的前提查證是對它那份舊版協定做的，triage 時要重查。
6. **關 issue 由匯入服務做，不由 `close_ticket.sh` 做。** `close_ticket.sh` 是唯一的關票方式、完全離線，
   不該因為網路或 token 出錯就關不了票。匯入服務每輪掃 `Source: gh#N` 的票，已 resolved／wontfix 而 issue 仍開著的，
   就留 Resolution 摘要再關掉。遠端因此免費拿到「處理完了沒」的狀態，不需要另做回寫。
7. **由常駐服務（`services.sh`）輪詢，不放在 `stop_gate.sh`。** Telegram 只負責通知，不負責傳票：
   bot 自己發的訊息依目前理解不會進自己的 `getUpdates`，而 `telegram_watch.sh` 的 allowlist 只收一個帳號。

考慮過、沒採用的：**另開獨立的 intake repo**（`inbox/<機器>-<UTC時間>-<slug>.md`，git push 當傳輸）。
它只需要 git，但要多開一個 repo、兩把 deploy key、自己定 ID 並處理同時推送；遠端也看不到處理狀態。

### 要新增或修改的

| 檔案 | 哪一端 | 做什麼 |
|---|---|---|
| 新增 `.protocol/tools/report_upstream.sh` | PC2（進 MANIFEST） | 檢查無票號票格式（含機器名），`gh issue create` |
| 新增 `.protocol/tools/import_issues.py` | PC1（不進 MANIFEST） | 匯入、配號、寫 `Source:`、commit；關掉已處理的 issue；`notify.sh` 通知 |
| `.protocol/docs/agents/skills/open-ticket/SKILL.md` | 兩端 | 加 Issues 出口：關鍵字、無票號票格式、交給 `report_upstream.sh` |
| `.protocol/tools/services.sh` | PC1 | 服務清單加 `import_issues`；沒有 `gh` 或 token 時 `ENABLED=0`（同 `telegram`） |
| `MANIFEST`、`.protocol/docs/agents/tools.md` | | 列入新工具 |
| `.protocol/tools/new_issue.sh`（選做） | 兩端 | release clone 守衛 |
| 測試 | | 不打 GitHub：在 `PATH` 前放假的 `gh`，回固定 JSON；`test_services_sh.py` 跟著服務清單改 |

不用改：`decider_loop`、`stop_gate`、`check_queue`、`close_ticket.sh`。匯入進來的就是普通的 `needs-triage / decider` 票。

repo 以外（使用者手動）：PC1、PC2 都裝 `gh`；建 fine-grained PAT（可以兩台各一把），token 的存放比照 `.env.notify`。
PC2 要等 `report_upstream.sh` 進了 release、再跑一次 `install.sh` 才拿得到。

建議拆兩張可以同時派的票：(1) PC1 端：`import_issues.py`、`services.sh` 與測試；(2) PC2 端：`report_upstream.sh`、
open-ticket 的出口、MANIFEST、`new_issue.sh` 守衛。共同點只有無票號票的格式，開票時先在 Decision 裡定死。

### 開票前還要裁的

- Issues 出口要做成 open-ticket 的一個分支，還是另開一個 skill。建議做成分支，免得兩份開票規則各自走樣。
- release clone 守衛要不要做。
- 關鍵字用什麼詞。
- 輪詢間隔。
- PAT 放哪裡、由誰換：fine-grained PAT 會過期。
- 兩台機器回報同一個問題會變成兩張票，這交給 triage 判斷重複，不屬於配號。

驗收突變的候選：讓匯入腳本跳過 `Source:` 去重，同一個 issue 匯入兩次，測試必須抓到開出了兩張票；
把「先 commit master」與「動 GitHub」對調，模擬 commit 失敗，測試必須抓到 issue 被關了卻沒有本地票。
