# 整合順序：合併後驗證

**這份文件會跟著 `install.sh` 投放**，協定 repo 和每個消費者讀的都是同一份。
PUSH 棒的提示詞、`stop_gate.sh`、`subagent_brief.sh` 指向的都是這裡，而不是任何一份 `CLAUDE.md`。
消費者的 `CLAUDE.md` 屬於消費者自己，投放不會去改它（`session-workflow/issues/226`）。

## 預設路徑

**全套 verify 不在任何一棒的關鍵路徑上。** 每一棒只跑覆蓋自己那段程式碼的測試檔，通過就 `--ff-only` 進 master。
全套測試由**唯一的背景驗證者**對 master 跑：綠了就用 CAS 推進 `verified`，紅了就 bisect 出 culprit 並發出通知。
全套失敗且輸出有 1–20 條 `FAILED ` node id 時，先在同一個 tip 把這些節點一起單跑 3 次，每次限時 600 秒。全套以最低 CPU 優先權跑，單跑以一般優先權跑——單跑要分得到 CPU，才分得出負載逾時與真的壞（issues/500、505）。
3 次皆 exit 0 就記為 flake，共用綠燈分支（CAS 推進 `verified`、清除 `red`／`red-tests`、發布版本、追上新 master），不 bisect、不寫 `red-history.tsv`；`--once` 回傳 0，CAS 失敗仍回傳 6。
每個節點記入 `flakes.tsv`；同一節點累積次數每逢 3 的倍數，就追加 `flake-alerts.tsv` 並通知。
`decider_loop` 不論 trunk 紅綠都讀取告警，以 node id 與累積次數為鍵排 `flake-` 回合，依 [trunk-red skill](skills/trunk-red/SKILL.md) 開票或更新既有未結票。
回合實際 exit 0 才把鍵寫入同一 verifier state 目錄的 `flake-alerts.handled`，重啟後也不重派；無可用 agent、啟動失敗或非零退出都保留到下一輪重試。同節點有新的累積次數會再排回合。
沒有 `FAILED ` 節點、超過 20 條、關閉確認或任一次單跑非 0，仍走原本的紅燈與 bisect 路徑。
bisect 時，若紅的節點 1–`RED_NODES_MAX`（預設 200，可用 `TRUNK_RED_NODES_MAX` 覆寫）條、在 tip 單跑仍紅，二分每一步只單跑這些節點（exit 4／5——那個 commit 還沒有這條測試——算綠），log 印 `二分只跑紅的 N 條節點`；單跑不紅（失敗依賴全套的交互作用）就印 `紅的節點單跑不紅，二分改跑全套`，照全套二分。
已知紅與二分的單跑逾時（exit 124）一律視為答案未知，改跑全套；二分途中逾時的那一步也用全套重判，之後各步沿用全套。flake 確認仍限 1–20 條。
單跑指令前綴與關閉方式見 [`protocol-config.md`](protocol-config.md) 的 `trunk_flake_rerun`。
**`master` 是樂觀主線（可以暫時是紅的），`verified` 是最後一個驗證通過（含確認為 flake）的 commit。**

```bash
WT=/abs/path/to/.worktrees/<task>     # 一律絕對路徑，不要依賴 cwd
REPO=/abs/path/to/repo

git -C "$WT" commit ...                                          # 先提交
"$REPO"/.protocol/tools/integrate.sh --post-merge "$WT" -- <覆蓋測試指令>     # merge master → 跑那幾個測試 → --ff-only（輸了自動重試）→ 清樹
"$REPO"/.protocol/tools/services.sh start                                  # 驗證者是常駐服務（trunk_verify.sh --watch），不綁 session，一個 repo 只會有一個
```

- **`<覆蓋測試指令>` 填你改到的那段程式碼的測試檔**，不是全套。沒有測試可跑（例如只改文件）就省略 `-- ...`。
- **覆蓋測試只要指定你自己的那一支。** 提到被改模組的測試、以及針對新增檔案的盤點型測試，
  由 `integrate.sh --post-merge` 透過 `related_tests.py` 自動補上（可用 `premerge_related_tests: false` 關掉，`issues/278`）。
  PUSH 棒的自動相關清單若超過 `suite_too_large` 的既有檔數上限，依優先序先跑前 `PUSH_TEST_FILE_LIMIT`（30）個高優先檔，
  其餘延後交給背景 `trunk_verify.sh`：輸出一行「先跑前 N 個高優先檔，其餘 M 個延後」，並逐行列出 `延後：<檔名>`；
  延後的檔不代表測試通過（`issues/629`）。覆蓋指令與其餘整合閘門仍須通過。
  未超限或非 PUSH 時照舊執行；舊協定沒有該函式時明示未套用上限並沿用原行為（`issues/463`）。
- **秒級的靜態檢查（lint、typecheck）放在 `.protocol.json` 的 `premerge_fast_checks`**（預設是空的）。
  `--post-merge` 會在 `--ff-only` 之前跑它們，任何一條失敗就 exit 12，master 不動。全套測試不要放這裡（`issues/237`）。
- **`trunk_verify.sh --watch` 遇到新的紅燈時，只報一次（紅檔＋通知），不退出。** `decider_loop` 從紅檔讀到紅燈就起回合開票、指名 culprit，不再需要重掛驗證者。
  如果 `red` 檔記錄的 tip 就是目前的 master，它不會重驗同一個紅燈，而是等 master 往前走；新 tip 驗綠後推進 `verified` 並清紅檔。
- **驗證者由 `services.sh` 管理，不必用 `run_in_background` 掛著。** 它跑滿 `SERVICES_FOR`（預設 24 小時）就會結束，
  到期後再執行一次 `./.protocol/tools/services.sh start`。repo 有了 `verified` ref 之後，驗證者沒在跑時，裁決端的收尾閘門會提醒你。
  第一次使用時，用 `./.protocol/tools/trunk_verify.sh --once` 建立 `verified`。
- 依據：2026-08-30 六張票共 8.8 小時的牆鐘時間裡，排隊等 verify 鎖花了 2.0h、verify 本身 1.9h，全都在各棒的關鍵路徑上
  （`session-workflow/issues/223`、`224`；做法參考 Anthropic 的 Scion）。

## PUSH 棒的測試與等待守衛

`push_suite_guard.sh` 在 `CLAUDE_PUSH_RUN` 非空時生效；互動 session 與裁決端不受這道閘門限制。
被拒絕時依下列方式調整指令：

- **測試指定覆蓋的檔案**：從票的驗收條件選測試檔（相關測試由 `integrate.sh` 自動補跑，不放進指令），
  例如 `python -m pytest -q tests/test_x.py`。閘門擋下 `make verify`、`make verify-steps`、`make test`
  與不帶測試目標的 pytest（只帶 `-k` 也會擋）；`integrate.sh -- …` 後的 pytest 同樣檢查。
- **等待要有上限**：含 `sleep` 的頂層 `until`／`while` 迴圈改包成
  `timeout <秒數> bash -c '<迴圈>'`。等整合完成時，直接在前景跑 `integrate.sh --post-merge`。
- **程序 pattern 避免比對到外層 shell**：`pgrep -f`／`pkill -f`（含 `-af` 等合併旗標）
  將 pattern 的第一個字元寫成字元類別，例如 `pgrep -f '[i]ntegrate.sh …'`。

守衛只檢查指令字面，巢狀 shell、變數展開與腳本內部的行為不在完整覆蓋範圍；
`pytest tests/` 刻意放行。協定 repo 另由 `tests/conftest.py` 依收集到的測試檔數兜底：
PUSH 棒裡一次 pytest 收到超過 30 個測試檔，就在收集階段以 exit 4 中止（`-k`／`-m` 不會讓它變少），
調整方式同上；消費者不載入這個 conftest，沒有這一層。選測試範圍與等待上限仍由該棒負責。

## 自動派工

`push_driver.py --watch` 在背景輪詢 `Owner: push` 的票，在容量允許的範圍內自動派工；救援、ready 與斷鏈續棒的定義及優先序見 [dispatch skill](skills/dispatch/SKILL.md)。
**不需要手動派工**；需要的時候，`stop_gate.sh` 會提醒你啟動它。

- **派工條件**：`Owner: push`、有宣告 `Touches:`，重疊候選依 [protocol-config.md](protocol-config.md) 的 `touches_mode` 篩選（啟動器限制亦見該處）；各類票的狀態條件見上方 skill。`Owner: decider` 的快車道票不派。
- **trunk 紅時只派修紅票**：`$XDG_STATE_HOME/claude-trunk-verify-<scope>/red` 存在時，救援、ready 與 review 續棒只考慮票頭 `Red:` 非空的票；仍須符合 `Touches:`、`After:`、容量與 agent 選擇等原有條件（`issues/389`）。派工篩選只檢查票頭是否有值，不比對 culprit；看板「有人接」的 culprit 比對與開票步驟見 [trunk-red skill](skills/trunk-red/SKILL.md)。
- **票頭的 `Agent:` 欄位**：票的第 4 行起到第一個空行之間（header 區）若寫了 `Agent: claude|codex|agy`，就固定該 agent，但仍須符合當前階段政策；不合格時等待、不默換。留空則由 `agent_pick.py` 依角色政策與剩餘額度動態選派（見 [dispatch skill](skills/dispatch/SKILL.md)）。
- **同時只有一個實例**：靠一把 `flock`（範圍是整個 repo），同一時間只會有一個 `--watch` 實例在跑；要停用可以用 `watcher_standdown.py` 宣告。
- **主機健康守門**：主機高負載暫緩或跨票連續撞牆鐘熔斷時，`push_driver` 會同時暫停救援與一般派工並發去重告警；高負載回落後自動恢復，熔斷須以 `./.protocol/tools/push_driver.py --reset-health-breaker` 或冷重啟 `push_driver` 解除（源碼熱重載不清除）。開關、門檻與狀態檔見 [protocol-config.md](protocol-config.md) 與 [tools.md](tools.md#自動派工)。

使用方式：

```bash
./.protocol/tools/push_driver.py --watch [--interval 60] [--for 28800]    # 預設 60 秒檢查一次，跑 8 小時
```

**平常不必直接跑它。** `./.protocol/tools/services.sh start` 會把它當成常駐服務啟動，不綁在任何 session 上；不要在指令列上等它結束。

## 不變的規則

- **整段一律用 `git -C <絕對路徑>`，不要依賴 cwd。** 如果把 `merge --ff-only` 寫在 `cd <worktree>` 之後，
  那條指令會讓該 branch 跟自己合併，然後回報 `Already up to date.`。
- **用 `--ff-only`，不要換成 `--no-ff`。** master 已經被推進過時，它會報錯（`--post-merge` 會重新 merge 再試，最多 3 次）；
  `--no-ff` 則會悄悄產生一個沒跑過你的測試的 merge commit。
- **看到 `Already up to date` 是紅旗，不是成功。** 十之八九是忘了 commit。
- **`git worktree remove` 不加 `--force`，`git branch -d` 不換成 `-D`。** git 拒絕執行，就是你的安全網。

- **票務 commit 不會讓整合中的棒重跑，程式碼 commit 仍然會**（`issues/285`）。`--post-merge` 輸掉 race 重試時，
  如果 master 從上一輪測試通過的那個 SHA 之後，多出來的只有豁免清單（`needs_reverify.sh --exempt-regex`）裡的檔案，
  就沿用上一輪覆蓋測試與相關測試的結果（`check_queue` 和 `premerge_fast_checks` 照跑）；只要有一個不在豁免清單的路徑，整組就重跑。
  依據：2026-10-28，`issues/281` 的 implement 棒做完只花 3 分鐘，整合卻耗了約 15 分鐘（41 個檔、531 條相關測試，每一筆票務 commit 都重跑一次）。

- **相關測試紅時先單跑失敗節點 3 次**（`issues/506`）。`integrate.sh --post-merge` 解析 `FAILED` 行（1–20 條），皆綠記為 flake、追加到 `integrate-flakes.tsv`（與 trunk 的 `flakes.tsv` 分開）並繼續整合；任一次紅、0 條或超過 20 條照舊 `exit 12`。覆蓋測試指令（`TEST_CMD`）不做這件事。

## `exit 11` 衝突自解與止損

`integrate.sh --post-merge` 遇非 `QUEUE.md` 衝突時回傳 `exit 11`，保留衝突現場不自動 `merge --abort`，並在 stderr 印出未合併衝突檔與 `master` 最近併入的 commit 摘要。

- **棒內自解**：由同一棒利用現場脈絡讀雙方 commit 解衝突、commit 並重跑覆蓋測試，再重跑 `integrate.sh --post-merge`（最多重試 2 次）。
- **止損**：若雙方改動語意不明或重試達 2 次仍衝突，執行 `git merge --abort`，在票檔說明衝突摘要並路由 `needs-triage / decider`，不可硬覆蓋他人改動。
- **審票紀錄**：凡在棒內解過衝突，必須在 `## Resolution` 簡記衝突檔與採用原則，供審票棒複查。

## 舊路徑（仍然可用）

互動 session 或裁決端改動橫跨很多檔案，或 master 正紅著、而想確定沒有讓它更糟時，可用這條；
PUSH 棒仍走上面的預設路徑：

```bash
git -C "$WT" merge master
cd "$WT" && make verify          # 包著 verify_lock.sh：一次只跑一個
git -C "$REPO" merge --ff-only <branch>
```

### 輸掉 race 之後：先問一個機械問題，不一定要重跑

```bash
./.protocol/tools/needs_reverify.sh <worktree>               # exit 0 不必重跑；exit 1 要重跑並列出檔案；exit 3 什麼都沒整合
./.protocol/tools/needs_reverify.sh --integrate <worktree>   # 答「不必」時，把 merge 與 --ff-only 一次做完
```

它問的是「master 在這段期間有沒有動到非文件的檔案」：

```bash
git -C "$REPO" diff --name-only "$BASE...$MASTER" \
  | grep -vE '^(\.scratch/|docs/|CLAUDE\.md$)'
```

**輸出為空 → 那次驗證仍然有效。** 非空 → 照常重跑。
**豁免清單逐項具名，每加一項都是一次新的裁決。**
這是協定內建的預設清單（消費者可在 `.protocol.json` 以 `document_exemptions` 覆寫）；`tests/test_needs_reverify.py` 會逐字比對這裡與 `needs_reverify.sh`，兩邊必須一起改。

## 整合與 trunk 驗證互相讓路（`issues/413`）

整合在第一次 merge master 前先拿 `integration_queue_lock` 的互斥排隊鎖，持有到快轉成功或退出，重試不放鎖。
順序固定為先排隊鎖、後讓路鎖；排隊最多等 `INTEGRATE_QUEUE_WAIT`（預設 1800 秒），逾時照舊競爭，trunk 驗證不拿排隊鎖。

`integrate.sh --post-merge` 在跑覆蓋測試與相關測試期間持有 `yield.lock` 共享鎖（多個整合可同時持有）；
`trunk_verify.sh` 每次驗證（含 bisect、`confirm_flake`）持有互斥鎖，所以兩邊不互搶 CPU。
整合最多等 `INTEGRATE_YIELD_WAIT`（預設 300 秒）、trunk 最多等 `TRUNK_YIELD_MAX`（預設 900 秒），逾時就不拿鎖照跑；
trunk 開一輪之前會先等 1 分鐘平均負載降到核心數的 75% 以下，最多等 `TRUNK_ADMIT_MAX_WAIT`（預設 1200 秒），開跑後用一般優先權（`issues/518`）；
不會中止正在跑的驗證。鎖路徑由 `repo_lock_scope.sh` 的 `integration_yield_lock` 給。

## master 紅了：只有驗證者報，只有裁決端開票

各棒只跑自己的測試檔，看不到別人造成的紅；**紅燈只由 `trunk_verify.sh` 回報一次**
（附上 culprit commit、發 Telegram，`verified` 停在最後一個綠的 commit）。

- **裁決端收到紅燈**：開一張票指名 culprit，票頭要有 `Red: <culprit 前 7 碼>`（看板與派工器只認這個，內文提到不算；紅的期間只派有 `Red:` 的票）。要修還是 revert，由那張票決定。**各棒不要自己去修別人的紅。** master 已前進過驗證者最後驗紅的 tip、驗證者又活著時，`decider_loop` 先等驗證結果；驗完仍紅或同一 culprit 的等待達上限才開票，驗完轉綠則不開。驗證者未啟動或沒有待驗提交時立即開票；等待上限的環境變數與預設值見 [工具索引](tools.md) 的 `CLAUDE_DECIDER_RED_WAIT_SECONDS`。驗證轉綠、`verified` 已含 culprit 時，`decider_loop` 把尚未開工（`ready-for-agent`、無 `Actor:`、無在飛棒、未被裁決回合認領）的 `Red:` 票改成 `needs-close / decider / close`，在飛狀態讀不到時保守不動；由關票回合依 [close-ticket](skills/close-ticket/SKILL.md) 判斷是否仍有待做事項。
- **紅燈期間 master 前進**：紅的節點 1–`RED_NODES_MAX`（200）條、culprit 仍是新 tip 的祖先時，先在新 tip 單跑那幾條：仍紅就沿用 culprit、**不跑全套**、不重發通知（log 印 `沿用 culprit …不跑全套`）；轉綠才跑全套。全套紅了，失敗集合沒有超出上次就沿用 culprit、不重新二分；出現新的失敗才重新二分（issues/472）。代價：紅燈期間別的 commit 帶進的新紅，要等原本紅的節點轉綠、那次全套才會發現。
- 裁決端自己往 master 提交的東西，同樣要走 `--post-merge` 跑覆蓋測試；全套交給驗證者。

## 關票共用阻塞

`close_ticket.sh`／`close_reproduced.py` 在共用守衛失敗時還原檔案並回傳 exit 6（目前為 `archive-guard`）；本票 `check_queue --ticket` 失敗仍回傳 1。
`decider_loop` 收到 6 會凍結整條關票路徑，保留待關票狀態；已有同名未結 `Blocker:` 票就沿用，否則只起一個 `blocker-` 回合，依 [open-ticket](skills/open-ticket/SKILL.md#關票共用阻塞) 開修復票。其他事件照常處理。
熔斷期間只有 `verified` 前進才在主樹重跑該守衛，轉綠即解凍並恢復所有被擋票（含修復票）的關票；不以修復票結案作解凍條件，也不計時重試。通知只在凍結與解凍各發一次。
