# 整合順序：合併後驗證

**這份文件跟著 `install.sh` 投放**，協定 repo 與每個消費者讀的是同一份。
PUSH 棒的提示詞、`stop_gate.sh`、`subagent_brief.sh` 指向的都是這裡，不是任何一份 `CLAUDE.md`
——消費者的 `CLAUDE.md` 是它自己的，投放不會改它（`session-workflow/issues/226`）。

## 預設路徑

**全套 verify 不在任何一棒的關鍵路徑上。** 一棒只跑覆蓋它那段碼的測試檔就 `--ff-only` 進 master；
全套由**唯一的背景驗證者**對 master 跑，綠了用 CAS 推進 `verified`，紅了 bisect 出 culprit 並通知。
**`master` 是樂觀主線（可以短暫是紅的），`verified` 是最後一個全綠的 commit。**

```bash
WT=/abs/path/to/.worktrees/<task>     # 一律絕對路徑，不要依賴 cwd
REPO=/abs/path/to/repo

git -C "$WT" commit ...                                          # 先提交
"$REPO"/tools/integrate.sh --post-merge "$WT" -- <覆蓋測試指令>     # merge master → 跑那幾個測試 → --ff-only（輸了自動重試）→ 清樹
"$REPO"/tools/services.sh start                                  # 驗證者是常駐服務（trunk_verify.sh --watch），不綁 session，一個 repo 只會有一個
```

- **`<覆蓋測試指令>` 是你改到的那段碼的測試檔**，不是全套。沒有測試可跑（只改文件）就省略 `-- ...`。
- **覆蓋測試只要指定自己那一支**：提到被改模組的測試與新增檔案的盤點型測試，由 `integrate.sh --post-merge` 用 `related_tests.py` 自動補上（`premerge_related_tests: false` 可關，`issues/278`）。
- **秒級的靜態檢查放 `.protocol.json` 的 `premerge_fast_checks`**（lint、typecheck；預設空）：`--post-merge` 在 `--ff-only` 之前跑，任一條失敗 exit 12、master 不動。全套不要放這裡（`issues/237`）。
- **`trunk_verify.sh --watch` 遇到新的紅燈會以退出碼 7 結束**——`decider_loop` 看到紅燈就起一個回合開票指名 culprit，
  再跑 `./tools/services.sh start` 把它拉回來
  （`red` 檔記的 tip 就是目前 master 時不會重驗同一個紅，等 master 前進）。
- **驗證者由 `services.sh` 管，不必用 `run_in_background` 掛**：它跑滿 `SERVICES_FOR`（預設 24 小時）就結束，
  到期再 `./tools/services.sh start`；repo 有 `verified` ref 之後，裁決端的收尾閘門會在它沒在跑時提示。
  第一次用 `./tools/trunk_verify.sh --once` 建立 `verified`。
- 依據：2026-08-30 六張票 8.8 小時牆鐘裡，排隊等 verify 鎖 2.0h、verify 本身 1.9h，全在各棒的關鍵路徑上
  （`session-workflow/issues/223`、`224`；思路來自 Anthropic 的 Scion）。

## 自動派工

`push_driver.py --watch` 在背景循環檢查 `Owner: push` + `ready-for-agent` 的票，自動派工至容量允許的範圍。
**無須手動派工**；`stop_gate.sh` 會在需要時提示啟動。

- **派工判準**：`Owner: push`、`ready-for-agent`、宣告了 `Touches:` 且不與現有 in-flight 重疊。`Owner: decider` 的快車道票不派。
- **trunk 紅時不派**：檢查 `$XDG_STATE_HOME/claude-trunk-verify-<scope>/red`；存在就停止派工。
- **`Agent:` 票頭欄位**：讀取 ticket 第 1-3 行的 `Agent: codex` 可覆寫預設 `claude`；此為事先授權（CLAUDE.md 規則）。
- **單一飛行**：一把 `flock`（repo scope），同時只有一個 `--watch` 實例掛著；`watcher_standdown.py` 可宣告停用。

使用：

```bash
./tools/push_driver.py --watch [--interval 60] [--for 28800]    # 預設 60 秒檢查一次，跑 8 小時
```

**平常不必直接跑它**——`./tools/services.sh start` 把它當常駐服務起，不綁 session；不要在指令行 wait 它結束。

## 不變的規則

- **整段一律用 `git -C <絕對路徑>`，不要依賴 cwd。** 把 `merge --ff-only` 寫在 `cd <worktree>` 之後，
  那條指令會在該 branch 上合併它自己，回報 `Already up to date.`。
- **`--ff-only`，不要換成 `--no-ff`。** master 被推進過時它會報錯（`--post-merge` 會重新 merge 再試，最多 3 次）；
  `--no-ff` 會靜默產生一個沒跑過你的測試的 merge commit。
- **`Already up to date` 是紅旗，不是成功。** 十之八九是忘了 commit。
- **`git worktree remove` 不加 `--force`，`git branch -d` 不換成 `-D`。** git 的拒絕就是安全網。

- **票務 commit 不會讓整合中的棒重跑；程式碼 commit 仍然會**（`issues/285`）。`--post-merge` 輸掉 race 重試時，
  若 master 自上一輪測試通過的那個 SHA 之後只多了豁免清單（`needs_reverify.sh --exempt-regex`）內的檔案，
  就沿用上一輪的覆蓋測試與相關測試結果（`check_queue` 與 `premerge_fast_checks` 照跑）；有任何一個非豁免路徑就整組重跑。
  依據：2026-10-28，`issues/281` 的 implement 棒做完只花 3 分鐘，卻在整合上耗了約 15 分鐘（41 個檔、531 條相關測試，每筆票務 commit 重跑一次）。

## 舊路徑（仍然可用）

改動跨很多檔、或 master 正紅著而你要確定自己沒有加重它時：

```bash
git -C "$WT" merge master
cd "$WT" && make verify          # 包著 verify_lock.sh：一次只跑一個
git -C "$REPO" merge --ff-only <branch>
```

輸掉 `--ff-only` 的 race 時，先問 `./tools/needs_reverify.sh <worktree>` 要不要重跑。

## master 紅了：只有驗證者報，只有裁決端開票

各棒只跑自己的測試檔，碰不到別人的紅；**紅只由 `trunk_verify.sh` 報一次**
（culprit commit + Telegram，`verified` 停在最後一個綠的 commit）。

- **裁決端收到紅**：開一張票指名 culprit，修好或 revert 由那張票決定。**各棒不要自己去修別人的紅。**
- 裁決端自己往 master 提交的東西，同樣走 `--post-merge` 跑覆蓋測試；全套交給驗證者。
