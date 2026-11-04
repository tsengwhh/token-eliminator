# 協定 repo 推上 GitHub 時，票要不要改成 GitHub Issues（2026-10-27）

**狀態：參考用的設計筆記，還沒有開票，也還沒有裁決。** 真的要推上 GitHub 時，從這裡開始。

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
