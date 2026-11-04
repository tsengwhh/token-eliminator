# session-workflow（發佈版）

讓多個 AI coding session（Claude Code、codex、agy）在同一個 repo 上一起工作的協定工具：
票是 `.scratch/` 底下的檔案，傳輸是 git，送達靠 hook，派工、驗證、裁決都是腳本。

這個 repo 是**只放工具的發佈版**：每個 commit 是協定一個測試全綠的版本，
沒有開發歷史與票。協定本身在另一台主力機上開發，**這裡只拉不推**。

## 需求

- Linux 或 WSL2（工具讀 `/proc`、用 `flock`／`setsid`；macOS 與原生 Windows 不支援）
- `python3` ≥ 3.9、`git`、`flock`、`timeout`、`rsync`
  （Debian／Ubuntu：`apt install util-linux coreutils rsync python3`）
- 已登入的 Claude Code；要派 codex／agy 棒的話，那兩個 CLI 也要各自登入

## 取得

這是私有 repo，用 **Deploy key**（唯讀）拉：

```bash
ssh-keygen -t ed25519 -C "<這台電腦的名字>"
cat ~/.ssh/id_ed25519.pub        # 貼到 GitHub repo → Settings → Deploy keys，不要勾 Allow write access
git clone git@github.com:tsengwhh/token-eliminator.git ~/session-workflow
```

clone 下來的位置就是「協定 repo」；之後裝進的每個 repo 都會記住這個路徑，**不要再搬它**
（搬了的話見 `docs/agents/INSTALL.md` §2 的覆寫方式）。

## 安裝到你的 repo

```bash
cd ~/session-workflow
./install.sh /path/to/your-repo --dry-run   # 先看會改什麼
./install.sh /path/to/your-repo             # 安裝（更新也是同一條）
```

目標 repo 在會被覆寫的路徑上不能有未提交的變更。裝完後在目標 repo 裡：

1. **貼兩段 CLAUDE.md**：`install.sh` 會印出來——一段給使用者層級的 `~/.claude/CLAUDE.md`
   （讓這台機器上還沒裝的 repo 找得到協定，貼一次就好），一段給這個 repo 的 `CLAUDE.md`。
2. **填 `.protocol.json`**：安裝時產生骨架；要保護的檔案（`protected_paths`）自己填。
   設定鍵見 [`docs/agents/protocol-config.md`](docs/agents/protocol-config.md)。
3. **提供 `make verify`**：協定唯一要求消費者提供的指令，跑什麼由你決定。
4. **建 `.scratch/QUEUE.md`**：全新的 repo 沒有它，`check_queue.py` 會報 `missing .scratch/QUEUE.md`。
5. **commit** 投放進來的檔案，再跑冒煙測試，三條都要 exit 0：

   ```bash
   ./tools/board.py && python3 tools/check_queue.py && ./tools/roster.py
   ```

完整步驟（含 `core.fileMode=false` 的情況）：[`docs/agents/INSTALL.md`](docs/agents/INSTALL.md)。

## 更新

```bash
cd ~/session-workflow && git pull
```

之後在已安裝的 repo 開 session 時，開場的 `auto_reinstall.sh` 會在安全時自己裝到最新；
也可以在該 repo 跑 `./tools/needs_reinstall.sh` 問「是不是舊了」（`exit 1` 會印出要跑的那一行）。

## 日常使用

在已安裝的 repo 裡：

```bash
./tools/board.py                       # 看板：未結的票、在飛的棒、trunk 狀態
./tools/services.sh start|stop|status  # 常駐服務（派工器、trunk 驗證、網頁看板、裁決 loop、Telegram）
./tools/new_issue.sh <feature> <slug>  # 開票
./tools/push_one.sh <票> implement|review --agent claude|codex   # 手動跑一棒
./tools/close_ticket.sh <票>           # 關票（唯一的關票方式）
```

全部工具：[`docs/agents/TOOLS.md`](docs/agents/TOOLS.md)。流程與角色：
[`docs/agents/ARCHITECTURE.md`](docs/agents/ARCHITECTURE.md)、
[`docs/agents/decider-role.md`](docs/agents/decider-role.md)。

## 使用須知

- **`tools/` 底下不要改。** 下一次安裝會靜默覆蓋；需要不同行為就改 `.protocol.json`，設定表達不了的回報給協定的維護者。
- **常駐服務是每個 repo 一組，不會自動啟動。** 要開發時在那個 repo 跑 `./tools/services.sh start`，只是看東西就不用；用完 `stop`。開機不會自動起（刻意不用 systemd）。
- **一個 repo 同時只能有一台電腦在跑服務。** 裁決端的租約只在本機，兩台同時跑同一個 repo 會重複裁決、重複派棒。
- **agent 額度是帳號共用的。** 每個 repo 的派工器（預設上限 3 棒）各算各的；多個 repo 同時開服務會一起消耗同一份 claude／codex 額度。
- **Telegram 憑證**放在各 repo 的 `.env.notify`（範本 `.env.notify.sample`，已在 `.gitignore`），**永遠不要 commit**。同一個 bot 只能有一個地方在收訊息，多台電腦各用各的 bot。
- **這個 clone 只拉不推。** Deploy key 是唯讀的；協定要改，回主力機改。
