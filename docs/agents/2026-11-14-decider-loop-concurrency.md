# 2026-11-14：decider_loop 單工的量測與多工方案（待使用者裁）

使用者 2026-11-14：decider_loop 一次只做一件、一個 turn 最長 15 分鐘，效率差，問多工的方案。

## 量測（本 repo 的 legs.tsv，`decider-turn finished` 列，2026-11-08～11-14）

- 184 個 turn，牆鐘中位數 89 s、p90 363 s、最長 901 s（撞 900 s 上限的有 8 個），合計 8.3 小時。
- **183 個間隔裡有 54 個 < 90 s，約三成的 turn 是一個接一個連著跑的**，也就是事件在排隊。
- 尖峰 11-13：84 個 turn、3.7 turn-小時。
- 執行期事件目錄的組成：telegram 102、triage 31、close 19、skills 18、red 14、flake 6、review 4。
  **Telegram 約佔一半。**
- 另外 `run_round()` 內 `close_reproduced.py` 是同步跑的（重跑審票突變），跑的時候整個迴圈也停著。

## 方案（照收益／成本排序）

1. **485（已開票、停放中）**：Telegram 拆走，事件量約減半。不需要另外做什麼。
2. **技能維護改派 PUSH 棒**：`skills-` 事件（18 個）不是裁決，是照 skill `skill-upkeep` 改文件，
   交給 push_driver 的 3 個並行槽，不佔裁決迴圈。
3. **關票改成非同步**：`close_reproduced.py` 在背景跑，迴圈繼續處理別的事件；結果在下一輪收。
   同一張票不重複起。
4. **兩條車道**：急件車道（red、flake）和一般車道（triage、review、close 失敗）各一個 worker，
   trunk 紅不會被一個跑 15 分鐘的 triage 擋住。
5. **一般車道做成 N=2 的池，以票為單位**：不同票可以同時裁，同一張票序列化。
   風險是兩個 turn 同時寫主樹：QUEUE.md 被兩個 Edit 覆寫（後寫的蓋掉先寫的）、`index.lock` 互撞。
   解法二選一：
   - a. 每個 turn 在自己的 worktree 做，收尾走 `integrate.sh`（只改文件的整合很快，衝突由 git 合併處理）；
   - b. 主樹寫入加一把 repo 範圍的鎖，turn 在「改檔＋commit」整段持有。a 比較乾淨，b 比較快但要靠 turn 自律。

## 建議

先做 1＋2＋3（風險低），跑一週再量排隊比例；
仍然常排隊才做 4、5。理由：Telegram 拆走後負載約減半，連著跑的三成很可能大半消失，
而 5 是唯一需要處理並行寫入的方案，成本最高。

## 更正（2026-11-14，開 490／491 時查到）

上面說「1＋2＋3 都不碰並行寫主樹」是錯的：技能維護改的是主樹文件；`close_reproduced.py` 規定只能在主樹跑、主樹要乾淨，
而且突變直接改主樹檔案（`.protocol/tools/close_reproduced.py:8–9`、`:92–99`）。所以 490 改用 PUSH 票（worktree + 整合），
491 把突變重現移到 detached worktree、只把最後的關票寫入留在迴圈主執行緒。關票耗時目前沒有記錄（`record_close` 無 `wall=`），491 先補量測。

## 2–5 合併重評（2026-11-14，使用者要求 4、5 也要做）

### 問題只有一個：多個寫者共用主樹

2（技能維護）、3（關票重現）、4（兩條車道）、5（並行池）卡的是同一件事：**同時有兩個以上的寫者在主樹改檔、commit**。
解掉這一件，四項就都只剩排程問題。

### 查到的事實

- 7 天內 master 上 538 個非合併 commit：482 個碰票檔、100 個碰 `.protocol/docs/agents/`、59 個碰 `QUEUE*.md`（大多是 `QUEUE-archive.md`）。
- `new_issue.sh` 配號已經跨 worktree 安全：鎖鍵是 git common dir + feature，並掃所有 worktree 與 `git log --all`（`.protocol/tools/new_issue.sh:113–190`，issues/32、42）。
- `QUEUE.md` 的寫者只有兩個：關票（`close_ticket.sh` 刪列並**重新編號**其餘列）與 Telegram 的「已記下」append（485 會移走）。重新編號代表**兩個並行的關票一定在 QUEUE.md 上衝突**，不能靠 git 合併。
- `QUEUE-archive.md` 每次關票在尾端 append 一列索引：純 append，用 git 的 `merge=union` 可以無損合併。
- codex 的 PreToolUse hook 只掛 `^Bash$`（`.protocol/tools/lib/codex_hooks.sh:5`）；codex 改檔用 apply_patch，**hook 攔不到**。而 decider turn 有 63% 是 codex。

### 兩個做法的比較

| | A. 每個寫者一棵 worktree，回主線走一個序列化的「落地」步驟 | B. 主樹寫入鎖 |
|---|---|---|
| 擋得住誰 | 所有 agent（不依賴 hook） | 只有 claude；codex 的 apply_patch 攔不到 |
| 漏改／蓋掉 | 由 git 合併處理，衝突會被看見 | 鎖外的寫入照樣互蓋 |
| 誤把別人的半成品 commit 進去 | 不可能（各自的樹） | 可能（`git commit -a`） |
| 並行度 | 思考、讀檔、寫檔都並行；只有落地序列化（約 1–2 秒） | 寫入期間序列化，turn 常在寫入後還跑測試，持鎖時間長 |
| 額外成本 | 每個 turn 開一棵樹（約 1–2 秒）＋落地 | 幾乎沒有 |

**B 對 codex 不成立，排除。採 A。**

### A 的組成

1. **落地工具 `land.sh <worktree>`**（只收文件類改動：`.scratch/`、`docs/`、`CLAUDE.md`、skill symlink；碰到程式碼就拒絕，請改走 `integrate.sh`）：
   在既有的整合佇列鎖下 `rebase master` → `merge --ff-only` 進 master → `worktree remove`（不加 `--force`）＋ `branch -d`。
   不跑測試——和今天裁決端直接在主樹 commit 一樣，由 `trunk_verify.sh` 在合併後驗。
   `.gitattributes` 對 `QUEUE-archive.md` 設 `merge=union`；其他衝突一律中止，保留分支，通知並交回。
2. **關票不並行**：`QUEUE.md` 的重新編號只能序列化。重現突變（耗時）在 detached worktree 背景跑、可以並行；
   最後的 `close_ticket.sh`＋commit 在落地鎖之下、在最新的 master 上做（同一把鎖，所以不會和其他落地互撞）。
3. **decider turn 在自己的 worktree 跑**：`decider_turn.sh` 加 `--tree`，`decider_loop` 開樹、跑 turn、turn 結束後呼叫 `land.sh`。
4. **排程（4＋5）**：急件車道 1 格（red、flake），一般車道 2 格（triage、review、close 失敗、技能維護）；同一張票同時只有一個 turn。
   decider_loop 改成非阻塞：每輪先收已結束的 turn，再補空格。
5. **技能維護（2）**就只是一般車道的一個 turn，不必再開 PUSH 票（490 的做法撤回）。

### 剩下的風險（只列）

- 兩個 turn 依據同一個舊的 master 狀態做判斷，例如同時為同一個現象開票。急件車道只有 1 格，可以避開最常見的「同一個紅燈開兩張票」；其他情況靠落地時 rebase 後的 `check_queue.py` 擋重號，重複的內容只能事後合併。
- 一個 turn 順手改了另一張票（skill decide〈併回不變式〉允許），剛好那張票也有 turn 在跑：落地時衝突、中止並交回，下一輪重跑。
- 人或互動 session 直接在主樹改東西沒有 commit 時，`--ff-only` 會失敗：落地回 exit 3，下一輪重試（和今天 `close_reproduced.py` 的語意一樣）。

### 切票（取代 490、491）

| 票 | 內容 | 依賴 |
|---|---|---|
| L1 | `land.sh` + `.gitattributes` union + 測試（衝突中止、拒絕程式碼、ff 失敗回 3） | — |
| L2 | `decider_turn.sh --tree`；decider_loop 改非阻塞、兩條車道、每張票互斥；技能維護走一般車道 | L1、485 |
| L3 | 關票拆兩段：重現在 worktree 背景跑，關票寫入在落地鎖下序列化；`record_close` 補 `wall=` | L1 |

L2、L3 都改 `decider_loop.py`，不能同時派。預期效果：Telegram 拆走（485）後負載約減半，再加上一般車道 2 格＋急件 1 格，7 天內 54 次連著跑的排隊大部分會消失；剩下的等待只有落地那 1–2 秒的序列化。
