# session-workflow（發佈版）

一套讓多個 AI coding session（Claude Code、codex、agy）在同一個 repo 裡分工合作的工具。
工作用「票」來追蹤，票就是 `.scratch/` 底下的 Markdown 檔；交接靠 git commit，
規則靠 hook 強制執行，派工、驗證、裁決都由腳本處理。

這個 repo 只放工具本身。每個 commit 都是一個通過完整測試的版本，不含開發歷史和票。
工具在另一台主力機上開發，**這裡只拉不推**。

## 需求

- Linux 或 WSL2。工具會讀 `/proc`，也用到 `flock`、`setsid`，所以 macOS 和原生 Windows 跑不起來。
- `python3`（3.9 以上）、`git`、`flock`、`timeout`、`rsync`。
  Debian／Ubuntu 可以直接裝：`apt install util-linux coreutils rsync python3`
- Claude Code 要先登入。要派工給 codex 或 agy 的話，它們的 CLI 也要各自登入。

## 下載

這是私有 repo。建議用唯讀的 **Deploy key** 取得存取權（不要開寫入權限），再 clone 到本機，例如 `~/session-workflow`。

clone 下來的這個資料夾就是「協定 repo」。之後每個裝了工具的 repo 都會記住它的路徑，
所以**放好之後就別再搬**。真的要搬，參考 `.protocol/docs/agents/install.md` §2 改路徑的方法。

## 安裝到你的 repo

```bash
cd ~/session-workflow
./install.sh /path/to/your-repo --dry-run   # 先看會動到哪些檔案，不會寫入
./install.sh /path/to/your-repo             # 正式安裝；之後要更新也是跑這一行
```

安裝會建立本機版本快取，並讓目標 repo 的 `.protocol` 指向它；協定工具不再複製進消費者。
上游投放集有未提交修改會拒絕安裝；消費者修改過的舊投放檔會保留並回報，請逐項處理。

裝完後，到目標 repo 做這幾件事：

1. **貼兩段設定到 CLAUDE.md。** `install.sh` 跑完會把內容印出來：
   - 一段貼到使用者層級的 `~/.claude/CLAUDE.md`。這樣這台電腦上其他還沒裝的 repo 也找得到工具，每台電腦只要貼一次。
   - 一段貼到這個 repo 的 `CLAUDE.md`。
2. **填寫 `.protocol.json`。** 安裝時會產生一份骨架。有不能被刪的檔案（例如資料庫），就自己填進 `protected_paths`。
   所有設定項的說明在 [`.protocol/docs/agents/protocol-config.md`](.protocol/docs/agents/protocol-config.md)。
3. **準備好 `make verify`。** 這是工具唯一要求你的 repo 提供的指令，內容自己決定，通常就是跑完整測試。
4. **確認 `.scratch/QUEUE.md` 存在。** 安裝器會建立缺少的 QUEUE 與 archive，既有內容保留。
5. **檢查並 commit 安裝產生的消費者設定**，然後跑下面三個指令做檢查，三個都要回傳 0：

   ```bash
   ./.protocol/tools/board.py && python3 .protocol/tools/check_queue.py && ./.protocol/tools/roster.py
   ```

更完整的說明在 [`.protocol/docs/agents/install.md`](.protocol/docs/agents/install.md)。

從複製模式升級請照 [遷移程序](.protocol/docs/agents/install.md#從複製模式遷移到-core-掛載)，
或把 [通用遷移提示詞](.protocol/docs/agents/core-migration-prompt.md) 交給下游 session。
發佈 clone 本身可直接讀 `docs/agents/core-migration-prompt.md`。 <!-- mount-literal: 發佈 clone 的實體文件 -->

## 更新

```bash
cd ~/session-workflow && git pull
```

拉完之後，已安裝的 repo 下次開 session 時，`auto_reinstall.sh` 會在確認安全後自動裝到最新版。
想手動確認，就在那個 repo 跑 `./.protocol/tools/needs_reinstall.sh`：回傳 0 代表已經最新，
回傳 1 代表版本舊了，它會印出要執行的更新指令。

## 日常使用

在已安裝的 repo 裡：

```bash
./.protocol/tools/board.py                       # 看板：還沒結的票、正在跑的工作、測試狀態
./.protocol/tools/services.sh start|stop|status  # 背景服務：派工、自動測試、網頁看板、裁決、Telegram
./.protocol/tools/new_issue.sh <feature> <slug>  # 開一張新票
./.protocol/tools/push_one.sh <票> implement|review --agent claude|codex   # 手動派一個 session 去實作或審查
./.protocol/tools/close_ticket.sh <票>           # 關票，只能用這個指令關
```

所有工具的清單在 [`.protocol/docs/agents/tools.md`](.protocol/docs/agents/tools.md)。整體流程和各角色的分工，看
[`.protocol/docs/agents/architecture.md`](.protocol/docs/agents/architecture.md) 和
[`.protocol/docs/agents/decider-role.md`](.protocol/docs/agents/decider-role.md)。

## 使用須知

- **不要改 `.protocol/` 指向的版本快取。** 更新會切換掛載點，多個 repo 也可能共用它。要調整行為就改 `.protocol.json`；設定做不到的，回報給工具的維護者。
- **背景服務要自己啟動，每個 repo 各一組。** 要開發的時候在那個 repo 跑 `./.protocol/tools/services.sh start`，只是看看東西就不用開，用完記得 `stop`。開機後不會自動啟動，這是刻意的。
- **同一個 repo 一次只能有一台電腦開服務。** 「誰負責裁決」的鎖只存在本機；兩台電腦同時跑同一個 repo，同一張票會被裁決兩次、派工兩次。
- **AI 的用量額度是整個帳號共用的。** 每個 repo 的派工上限（預設同時 3 個 session）是分開算的，同時在好幾個 repo 開服務，會一起消耗同一份 claude／codex 額度。
- **Telegram 的憑證放在各 repo 的 `.env.notify`。** 範本是 `.env.notify.sample`，這個檔已經列在 `.gitignore`，**絕對不要 commit**。同一個 bot 只能有一個地方在收訊息，所以每台電腦要用不同的 bot。
- **這個 clone 只拉不推。** Deploy key 是唯讀的。要改工具，回主力機改。
