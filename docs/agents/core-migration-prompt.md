# 從複製模式遷移到 core 掛載：交給下游 session 的提示詞

把下面兩個佔位換成本機絕對路徑，再將本文件交給下游 repo 的 session 執行。
協定 clone 是從 GitHub 拉取的發佈版；開發用 clone 請先由維護者確認可交付版本。

---

你要把下游 repo 的 session-workflow 從複製模式切到 core 掛載模式。

```bash
UP='<協定 clone 路徑>'
DS='<下游 repo 路徑>'
```

按順序執行下面步驟，每一步都記錄指令、exit code 與驗收結果。
任一條不符合預期就停止後續遷移，附 log 回報使用者；保持現場，回復由使用者決定。
只修改 DS 的遷移相關檔案；UP 只讀，不改協定、不切發佈版、不推送。
保留現有依賴環境；需要安裝套件或重建環境時先回報。
commit 訊息用英文，回報用繁體中文。需要保存輸出時使用重導向，直接取得指令的 exit code，避免管線吃掉錯誤。

## 0. 前提檢查

- 用 `pwd` 確認你在 DS 主樹；記下 `PRE=$(git -C "$DS" rev-parse HEAD)`。
- 使用者先在發佈 clone 完成 `git pull --ff-only`。檢查 `git -C "$UP" status --porcelain` 為空，
  `git -C "$UP" rev-parse HEAD origin/main` 兩行相同，記下 `UPSHA=$(git -C "$UP" rev-parse HEAD)`。
  發佈版不需要本機開發票或 `verified` ref。
- 依 DS 現有安裝提供的服務管理器與看板，列出服務、在飛的 PUSH 棒與狀態；
  等棒結束，只停 DS 自己的服務並記下服務名。辨認不出所屬 repo 的行程就回報。
- `git -C "$DS" status --short` 必須乾淨。若只有已追蹤的 `.scratch/rule-hits.log` 有變更，
  可先 `git -C "$DS" rm --cached .scratch/rule-hits.log`，以 `chore: stop tracking rule-hits.log` 提交；檔案留在磁碟。
  其他未提交變更先交使用者處理。記下舊版本鎖及現有 `.protocol.json`、hook 設定供比對。

驗收：來源版本可查、下游乾淨、沒有在飛棒與下游服務，PRE 與 UPSHA 已記錄。

## 1. dry-run

```bash
(cd "$UP" && ./install.sh "$DS" --dry-run)
```

驗收：exit 0，DS 的 Git 狀態與版本鎖沒有變化。逐項看安裝器的預告：
只移除可證明與舊版 MANIFEST 投放內容相同的檔案，修改過的顯示「與上次投放不同，沒有刪」。
確認「移除後會失效的引用」與「可能殘留的協定測試複本」各項，保留完整輸出供第 4 步判斷。
舊版本無法辨認、未知的移除項或預告與預期不符時回報；不要自行放寬刪除範圍。
既有 `.protocol.json` 應保留；版本快取、目標掛載與鎖檔都只預告，不寫入。

## 2. 安裝

```bash
(cd "$UP" && ./install.sh "$DS")
```

驗收：exit 0，實際處理與預告一致。檢查 `git -C "$DS" status --short` 與 diff，
記錄安裝器有沒有提交；只把逐項確認的安裝變更提交，訊息可用 `chore: migrate protocol to core mount`。
保留消費者自己的工具、領域文件與設定；對保留的改版投放檔逐項回報。

## 3. 掛載與設定檢查

在 DS 執行以下檢查：

- `readlink .protocol` 指向本機 `${XDG_DATA_HOME:-$HOME/.local/share}/session-workflow/<UPSHA>`，
  目標目錄有 `.protocol-core` 標記。
- `python3 .protocol/tools/internal/protocol_core.py lock-read .` 第一行等於 UPSHA，第二行是 UP。
- `./.protocol/tools/needs_reinstall.sh` exit 0。
- 檢查 `.claude/settings.json`：每條 hook 指令與 statusLine 所引用的 `.protocol/…` 路徑都存在。
  含 shell 前綴或變數時，解析出實際檔名再檢查；自訂 hook 也要逐條確認。
  **只檢查存在性，不實際執行 hook 或 statusLine**；它們可能更新安裝或讀取收件匣。
- 列出舊投放目錄的剩餘檔案，對照安裝輸出：消費者自有檔保留，改過的協定檔逐項處理，空目錄才移除。

驗收：掛載、版本鎖與來源一致，每個設定引用都有目標檔案。

## 4. 消費者端舊引用（逐項判斷）

以安裝器第 1 步的兩組輸出為起點，檢查 Makefile、規則書、skill 與測試等消費者自有檔。
安裝器只回報，不會代改這些引用；其 basename 比對可能誤報，不能批次替換。

- 仍是消費者自己的工具：保留原引用。
- 引用已移除的協定工具：找出 `.protocol/` 內的實際位置（含 `lib/`、`internal/`、`hooks/`），再改引用。
  例如 verify wrapper 應指向 `.protocol/tools/internal/verify_lock.sh` 與 `.protocol/tools/internal/verify_head_guard.sh`。
- 疑似上游測試複本：比較內容；只測協定且上游已有覆蓋才刪，含消費者行為則保留並改路徑。
- 歷史紀錄保留；不確定的項目列出並回報，不能當作已通過。

驗收：每個回報項目都有處置及理由，現行入口不再引用已移除的協定檔。
檢查 diff 後以 `chore: point consumer references at protocol mount` 提交。

## 5. 下游驗證

在 DS 執行 `make verify`，直接記錄 exit code 與 log。這是下游的遷移驗收。

驗收：exit 0。失敗時以 PRE 的獨立 worktree 比對原狀；只處理遷移造成的路徑與缺檔，
其他錯誤列入回報。不能把原本就紅當作本次驗收通過。

## 6. 冒煙測試

在 DS 分別執行並記錄：

```bash
./.protocol/tools/board.py
python3 .protocol/tools/check_queue.py
./.protocol/tools/roster.py
./.protocol/tools/new_worktree.sh core-migration-smoke --detach HEAD
```

驗收：各指令 exit 0，新 worktree 的 `.protocol` 指向同一版本，印出的整合指令可找到工具。
確認乾淨後以 `git -C "$DS" worktree remove "$DS/.worktrees/core-migration-smoke"` 清理（不加 force）。
若名稱已存在，先回報，保留原樹。

有未結票時選一張跑 `./.protocol/tools/push_one.sh <票檔> implement --dry-run`，
驗收 exit 0 且沒有缺檔或 import 錯誤；沒有票就註明略過，不開新票。
只重啟第 0 步原本在跑且屬於 DS 的服務，以 `./.protocol/tools/services.sh start <服務名...>` 執行，
再查 status 確認活著；原本沒開服務就維持關閉。

## 回報

列出 PRE、安裝後 HEAD、UPSHA，每步 exit code、log 路徑與驗收結果；
附安裝及舊引用修正的 commit、保留／刪除的檔案與判斷理由、未處理項目。
任何失敗或未處理項目都要明列，交給使用者決定下一步。
