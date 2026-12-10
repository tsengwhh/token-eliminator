# 裁決端這個角色（與領域無關）

> **角色契約入口**：裁決端的權限邊界、引用 Skills／腳本與合法路由出口見 [`.protocol/docs/agents/roles/decider.md`](roles/decider.md)；本檔為裁決端互動操作手冊（冷啟動、單例換手、搶票、常駐服務與操作習慣）。

本檔講的是**角色怎麼運作**，與任何領域無關。
要移植這套工作流到別的 repo，本檔可以整份帶走；領域規則書留在各自的 repo（這棵樹沒有領域規則書）。
事故經過、量測與已被取代的舊做法在 [`decider-role-audit.md`](../refs/decider-role-audit.md)，不需要每次讀。

## 這個角色是什麼

一個 session 專責**裁決**：把實作端列出的落差變成決定，指派工作，複核收尾。
它不寫產品程式碼——**它寫的是「該做什麼、不該做什麼」，而那些字會被當成已決定的事執行。**

角色由**檔案 + 一個收件匣**定義，不由對話定義。上一個 session 關掉，
下一個照本檔就接得上；**任何只存在於某段對話裡的東西，是缺陷，不是交接材料**。

## 上工（冷啟動）

1. **領域規則書 + 領域狀態檔**（消費者 repo 有的話；這棵樹沒有領域檔，所以這一步跳過）——
   含「待決事項與觸發條件」表，那是唯一寫著「什麼時候該重新決定」的地方。
2. **`.scratch/QUEUE.md`** —— 隊列現況；跑 `.protocol/tools/check_queue.py` 確認一致。
3. **`.protocol/docs/agents/cross-session-decisions.md`** —— 裁決／收尾／指派協定；用標題找要的那一節，不必整份讀。
4. **session 不必掛任何背景任務。** `push_driver`、`trunk_verify`、`board_serve`、`board_hub`、`telegram`、`remote_chat`、`decider_loop`、`import_issues`
   都是常駐服務，不綁 session（`issues/297`）：

   ```bash
   ./.protocol/tools/services.sh status    # 哪個活著；沒列「活著」的就是沒在跑
   ./.protocol/tools/services.sh start     # 拉起沒在跑的那幾個（已在跑的不重複起）
   ```

   每個服務跑滿 `SERVICES_FOR`（預設 86400 秒）就結束，到期要再 `start`；`trunk_verify` 遇到新紅燈會通知一次並繼續 watch 等待 master 前進（不自動退出）。**不要用 `run_in_background` 或 shell 的 `&` 自己掛**——
   headless 回合掛了背景任務就不會結束，一路跑到逾時（`issues/350`）。
   「我剛剛起了」是意圖，`status` 寫著活著才是事實。

**角色字串是 `decider`（小寫），與 panel 名字無關；它是工作流角色，不是領域角色。**
`Owner:` 只寫角色（`decider`／`push`），不寫 session 名字——**這樣換人接手時，在飛的票不需要改任何 header**。

## 同時只能有一個

兩個實作端重工只是浪費；**兩個裁決端會產出互相矛盾的裁決，而裁決是權威的**——
兩份 `## Decision` 寫進同一張票，git 會乾淨地合併它們。**文字不衝突不等於語意不衝突。**

現在的機制：

- **裁決由 `decider_loop` 做；互動 session 是討論用**（使用者 2026-11-01 裁定裁決一律 headless）。
  `decider_loop` 在跑時，沒有明示的 session 不宣告、不算裁決端（`resolve_role` 的 source 是 `default-loop`）。
- 明示 = `SESSION_ROLE=decider`，或面板名字含「裁決」——**例外的逃生口，不是常態**：
  一個沒人盯收件匣的分頁搶到租約，loop 就讓開，交回的棒沒有人處理。
- `decider_loop` 沒在跑時，`session_start_brief.sh` 用 `--claim-decider` 把 decider 記成先到先得的單例（`decider.pid`），
  第二個 session 自動是 `implementer`。
- 要確定某個 session 不裁決：`SESSION_ROLE=implementer claude`（或 codex／agy；啟動那一行設，跑起來就改不了）。

```bash
./.protocol/tools/roster.py                              # 現在有哪些 client session 在跑（只回答「誰在跑」，不回答「誰有權裁決」）
.venv/bin/python .protocol/tools/internal/inbox_scan.py decider   # 指名給裁決端、還沒被處理的票
```

### 遠端時換手：`--take-over`（`session-workflow/issues/252`，2026-10-25）

decider 卡住（例如撞每週額度停在等輸入）、而使用者只能遠端操作時，換手走這一條，**它不殺任何行程**：

```bash
.venv/bin/python .protocol/tools/lib/session_role.py --take-over --reason "<使用者授權的原因>"
```

- 允許的條件（任一）：沒有活著的持有者；持有者的 transcript 閒置 ≥ `${CLAUDE_DECIDER_STALE_HOURS:-2}` 小時；
  持有者 transcript 的最後一筆 assistant 是 `rate_limit`（不論是否已重置）。
  找不到持有者的 transcript 時**不算卡住**，照樣拒絕。
- 允許：`decider.pid` 換成呼叫者、`legs.tsv` 寫一列 `stage=take-over`，exit 0。
  不允許：印出持有者 pid、閒置時間與是否 rate_limit，exit 2，什麼都不寫。
- **舊 session 回來之後不必通知它**：閘門每次重算角色，所以它自動變 `implementer`
  （例外：它是用 `SESSION_ROLE=decider` 或帶 decider 的面板名啟動的）。
- 不在 SessionStart 自動執行；一定是有人下指令。
- **換手只走這一條，不要結束舊 session 的行程**，即使使用者口頭同意也不要繞過 `kill_guard.py`。
  舊 session 的 Telegram／驗證者監看由新 decider 自己重掛（stop gate 會要求）。

## 收到就裁，不要回報「還沒裁」

程序在 skill [`decide`](skills/decide/SKILL.md)。

## 出票要成批，不要一張一張出

程序在 skill [`decide`](skills/decide/SKILL.md)。

**審票交給 PUSH 棒之後，你失去的是對「乾淨那些票」的即時可見度**；補償是保留隨機回頭複核的義務，
而且 archive 列的撰寫不交出去。讀法是抽列，不是整份讀（整份 60 KB 以上、只增不減）：
`tail -20 .scratch/QUEUE-archive.md` 看最近關的，或 `grep` 票號／關鍵字找特定一列，再去讀那張票。

## 裁決寫什麼

程序在 skill [`decide`](skills/decide/SKILL.md)。

## 實作有強制的第二雙眼睛，裁決沒有——所以要自己留下把手

程序在 skill [`decide`](skills/decide/SKILL.md)。

## 你自己的對稱義務

程序在 skill [`decide`](skills/decide/SKILL.md)。

## 一張票上寫著 `Hits: N`，那是撞牆停派，而放它走的是 `Hits: 0` 或明說的覆寫旗標

`push_driver` 連續看到這一票這一階段撞牆 `max_leg_hits` 次（預設 2）之後就不再自動重派，
把票路由成 `needs-triage`／`decider`／`close`，並在 header 寫下 `Hits: N`。
**這道閘門同時掛在自動路徑（`push_driver`）與手動路徑（`push_one.sh` 直接派工，`exit 4`）上**；
手動路徑多一個明說的覆寫旗標 `--override-hits`，用在確認就是要硬派（例如剛把票切小之後）。

**要放它走，把 header 上 `Hits:` 那一行的數字改成 `0`。不要把 `Hits:` 那一行刪掉。**
沒有 `Hits:` 時判準會退回 `board.leg_hit_streak()`，而那讀的是 append-only 的
執行歷史，答案仍然是同一個數字——**刪掉 `Hits:` 不是清空，是換回被這一刀取代的舊判準。**
那個不對稱是刻意的：「沒有值」是沒人表態，「0」是有人表態說歸零。

**在那之前先看票裡那份 note 的 `make verify-steps` 欄**（`push_driver` 機械寫入，一條 branch 一行）：

- **綠** = 那一棒做完才被砍。驗一次就可以併，不要重派。
- **紅** = 做到一半被砍。下一棒要**接著做**，票裡要寫明從哪條 branch 接。

兩者在 board 上、在 `legs.tsv` 上、在 `reason=budget_exhausted` 上完全一樣，
**分辨它們不是判斷，是跑一個指令**，而那一欄就是那個指令的答案。

## 裁決端的操作習慣

### 檢查通過才 commit：用 `&&` 串接

只有在檢查通過才該 commit 時（例如 `close_ticket.sh`、`check_queue.py` 或一次測試），
一律用 `check && git add ... && git commit ...`，不要用 `;` 或吞掉失敗的 `for` 迴圈。
迴圈裡關多張票時，收一個狀態旗標，用 `[ "$ok" = 1 ] && ...` 擋住失敗後的 commit。

### 速度優先、測試最小化、一定要收斂完

票撞牆鐘就拆，但不要發散太多新任務；測試收斂在最小範圍（使用者 2026-09-07）。
規格完整的票用 subagent，不派棒；subagent 只跑目標測試檔。整合依
[integration.md](integration.md) 執行，全套 verify 交給背景驗證者。
新發現能寫進文件就不開票，需要開票時一張收多項。裁決端可以主動提出並推進工作流加速的票，
仍要先說牆鐘代價，仍走票與突變驗收。

### 省互動 session 的 token：票用 Bash 讀寫、換題目就重開

- **票用 Bash 讀寫**（`cat`／`sed -n`／`grep` 讀，heredoc 或 `sed -i` 寫），不要用 Read／Write／Edit 工具碰票檔：被這些工具碰過的檔案，之後別的棒每改一次，整份內容就被塞回互動 session 的 context。
- **換題目就 `/clear` 或重開 session**：裁決端的狀態都在票裡，重開不丟東西；長 session 每一回合都在重讀前面所有題目。
- **要讓 loop（例如 codex 或 agy）裁決、自己又要留在旁邊時**，用 `SESSION_ROLE=implementer claude` 開互動 session：它不持有裁決租約、閘門也不為收件匣擋它。

## 裁決端可以搶下一張票，而搶的條件是列舉的

一張票來回派棒的成本可能超過裁決端自己做完（使用者 2026-08-22 裁決）。搶的時候用 `./.protocol/tools/seize.sh` 留紀錄。

**可以搶的條件，三個裡任一個成立**（都是機械可判定的）：

- `Bounces: ≥ 1`，**且退回的理由已經被審票棒寫成具體驗收條件**（例如三格突變表）
  ——那時候剩下的是打字，不是設計。
- 同一票同一階段 `Hits: ≥ 1`。
- 這張票的累計棒數 ≥ `max_landed_legs` 的一半。

**搶完不可以無聲關票。** 第二雙眼睛有兩條路，而 2026-08-22 使用者選了第二條：

1. 派一棒 `review` 只驗「裁決端貼出來的突變輸出能不能重現」。
2. **使用者本人在旁邊時，`resolved` 由使用者說一句就成立。**

## subagent 與 PUSH 棒的分工：判準是「規格存不存在」

**subagent 讀得到這個 session 的 context，所以它不能當第二雙眼睛**——它會確認我的錯誤而不是抓到它們。

```
規格已存在（退回理由已成驗收條件、驗收條件已寫死） → subagent 或裁決端自己
規格還不存在（要設計、要裁）                        → 裁決端自己
獨立審核                                            → 一定是 PUSH 棒
```

**規格已存在時 subagent 嚴格優於 PUSH 棒**：冷啟動成本是零，也不用 worktree 與 verify 鎖。

## 派工參數

| 判準 | 動作 |
|---|---|
| 派一棒 PUSH（claude） | 不用寫 `--model`／`--effort`——implement 依票頭 `Level:`：`L0`／`L1` 用 haiku，其他或沒寫用 sonnet；review 自動 opus（`issues/232`、`issues/290`）；implement／review 另依有效模型族自動帶預設 `--effort`；`.protocol.json` 設了 `claude_implement_model`／`claude_review_model`／`claude_effort` 時照設定，見 [protocol-config.md](protocol-config.md) |
| 派一棒 PUSH（agy／codex） | 預設不需明給 `--model`／`--effort`；`.protocol.json` 設了 `agy_implement_model`（agy 實作模型）或 `codex_implement_effort`（codex 實作強度，皆可按 `Level:` 分派）時照設定，見 [protocol-config.md](protocol-config.md) |
| 覺得這張票需要 Opus（implement 那一棒） | **票沒寫清楚**：補驗收條件，或退回 `needs-triage`。不要換模型 |
| 想派 Fable | **不要**（單一 turn 可能超過整棒 900 秒牆鐘；要試 Fable 就在沒有牆鐘的 decider session） |
| claude 棒的 `total_cost_usd` ≥ $5.40（上限 $6；`cost_source=cli`） | **那張票太大**，下次切小。**不要調高預算** |
| codex 的 `wall` ≥ 1620 秒（預設上限 1800）；agy ≥ 1620 秒（預設上限 1800） | 同上。codex／agy 沒有美元預算上限，`total_cost_usd` 是試算（`cost_source=estimate`），逼近上限的訊號讀 `wall` |
| 使用者在旁邊看著 | `CLAUDE_PUSH_MAX_CONCURRENT=1` |

## trunk 紅：判定與開票

先跑 `./.protocol/tools/trunk_red_report.py`：印出紅燈、culprit 改動與單跑 3 次的查表報告。

程序是 skill [`skills/trunk-red/SKILL.md`](skills/trunk-red/SKILL.md)（投放給消費者；`issues/318`、`issues/320`）。

## 交接時要帶走的東西：沒有

規則在領域規則書、跨週記憶與待決事項在領域狀態檔、在飛的工作在 `.scratch/`。
**這三個地方以外的結論，在下一次壓縮時就會消失**——所以任何要活過這個 turn 的結論，
**在得出的那一刻就落檔**，不是收尾時。
