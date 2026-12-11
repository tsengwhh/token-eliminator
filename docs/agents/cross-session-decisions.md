# 跨 session 決策：實作端提問，決策端裁決

> **本檔提到的檔名有一部分不在這棵樹裡。** 上游的領域規則書與領域狀態檔、
> **docs/report/2026-08-08-\*.md**、槽位時代的 **inbox_watch.sh** 與它的測試，都留在上游 repo
> （2026-08-16 拆 repo 時沒有搬，見 `CLAUDE.md` 開頭）。
> **它們在本檔一律以粗體而非反引號出現**，因為反引號在這裡的意思是「這棵樹解析得到」。

兩個以上的 session 併行時，實作端會遇到**需要決策而非需要實作**的落差
（規格與程式現狀不一致、兩個都合理的選項、看起來該改但可能是刻意的設計）。

**這種落差不可以由實作端安靜地自行取捨**（`CLAUDE.md`「不一致要說出來，不要安靜地調整」）。
但也不該停下來等 —— 停等會讓不受影響的工作一起卡住。


> **稽核版**（為什麼當初這樣決定、事故經過、量測數字、被否決的替代方案）搬到
> [`cross-session-decisions-audit.md`](../refs/cross-session-decisions-audit.md)——
> 這裡只留「下一個 session 要怎麼操作」（`session-workflow/issues/195`）。

## 協定

傳輸就是 **`.scratch/` 的票檔 + commit**。`.scratch/` 沒有被 gitignore，所以 commit 本身就是通道，
不需要另外的訊息機制。

**狀態只住在檔案的第 1–2 行。** `Status:` 與 `Owner:` 必須是檔案最前面那兩行；
在內文（例如 Resolution 的結尾）寫一句「`Status: needs-triage`、`Owner: decider`」**不算**——
推論：**一張 `resolved` 的票不能包含待裁決的問題。** 若主體做完但有殘留問題，
拆成新票（或把整張票留在 `needs-triage`），不要把問題埋在已結案的檔案裡。

**動過 `QUEUE.md` 就跑 `.venv/bin/python .protocol/tools/check_queue.py`。** 它比對表與票 header 兩個方向
（已結案卻還在表上、開著卻不在表上）。理由與上一段同源：表裡的列是票的平行摘要，會漂移；
**而票的 header 是唯一真相，所以漂移是機械可偵測的**——不要用紀律解決能用檢查解決的事。

**實作端遇到落差時：**

1. 在票檔底部 append 問題（寫清楚：落差是什麼、你看到的兩個以上選項、各自的代價）。
2. `Status:` 改 `needs-triage`，`Owner:` 改決策端角色（`decider`）。
3. commit。
4. **繼續做不受影響的部分，不要停等。**

**決策端裁決時：**

1. 在同一個票檔 append `## Decision（<角色>，<日期>）`。
2. `Status:` 改回 `ready-for-agent`，`Owner:` 改回 `push`（快車道當場做完時留 `decider`），`Stage:` 改回 `implement`。
3. **逐條回答，並明寫「不要做什麼」** —— 裁決的價值一半在排除，
   否則實作端會為了讓某個算錯的例子成立而去壓別的參數。
4. commit。

理由見稽核：[第二輪拆分 01：協定](../refs/cross-session-decisions-audit.md#second-split-01)。

## 收尾也要路由：**關票的永遠是另一方**

做完最後一筆改動的人**不關票**，改成 `Status: needs-review` / `Owner: <另一方>`，
然後往下一張，不要停等——`needs-review` 不擋任何人。

理由見稽核：[第二輪拆分 02：收尾也要路由](../refs/cross-session-decisions-audit.md#second-split-02)。

### 裁決端關票時要做的三件事

驗證轉綠自動送結案的未開工修紅票，先依 [close-ticket](skills/close-ticket/SKILL.md) 的對應分支逐項判斷；下列 Review／突變要求適用於已有實作的票。

1. **讀那份 Review**，確認規則②的三件事有實際輸出（不是結論），且含程式碼的改動已在 `verified` 內。不足就打回 `needs-review` 或 `needs-triage`。
2. 透過 `./.protocol/tools/close_reproduced.py <票檔>`（檢查審票棒貼的重現指令與紅綠輸出（不重跑突變；票頭 `Mutation: none` 且 Review 僅有 `重現：不適用 — <理由>` 時免突變），無 Review 段時則先驗 `review_policy.review_required`（票頭與估算（`ticket_level.estimate`）皆須為 L1），僅放行 L1 且不在例外清單的票並於隔離樹重跑 Resolution 突變；通過後自動寫 `## 關票`、呼叫 `close_ticket.sh` 與 commit）或 `./.protocol/tools/close_ticket.sh <票檔>` 關票（不可手改三個檔案）。
3. **回報**：這是這條規則存在的理由。回報要含**完成度與時程**，不只「做完了」——
   哪些開著、哪些在審、哪些關了、各花多久、有什麼被擋住。

理由見稽核：[第二輪拆分 03：裁決端關票時要做的三件事](../refs/cross-session-decisions-audit.md#second-split-03)。

### ① 路由：P4 之後只有一個方向

**做完最後一筆改動的人寫 `Status: needs-review`，`Owner: decider`。** 就這樣。


**在 PUSH 的鏈裡這一步是自動的**：`implement` 棒把 header 改成
`needs-review / push / review`，同一個行程 `exec` 接第二棒；
`review` 棒審完改成 `needs-close / decider / close`，**鏈到此為止**
（`push_one.sh` 讀 committed header，發現 `Owner` 不再是 `push` 就停）。
票頭與估算（`ticket_level.estimate`）皆為 L1 且 `Touches:` 不在 `.protocol/tools/lib/review_policy.py` 例外清單的實作棒，可直接改為
`needs-close / decider / close`（Resolution 附 `重現：` 行與紅綠輸出），由關票端驗規則並重跑突變，鏈到此為止。

理由見稽核：[第二輪拆分 04：① 路由](../refs/cross-session-decisions-audit.md#second-split-04)。

### ② 審票的最低動作：重新量，不是讀一遍


審票的人要做的是：

- **自己重跑票的覆蓋測試檔**，並確認**驗證前後 HEAD 相同**（全套 `make verify` 由背景 `trunk_verify.sh` 在合併後跑，`push_suite_guard.sh` 會擋下 PUSH 棒跑全套）
- **自己重算對方報的關鍵數字**（測試數、覆蓋範圍、`grep` 的結果）
- **對新加的守衛做一次突變**：把它該擋的東西塞回去，確認它會紅，再還原

**做不到這三件就不是審票。**

**Review 裡要貼實際輸出，不是結論。** 「突變過了」不算，要有那幾行 `FAILED`。

**退回或升級（`Bounces:` 加一、或路由 `needs-triage`）的 Review 段，第一段結論之後加一行**
（`session-workflow/issues/214`，2026-09-08）：

```
Rule: <CLAUDE.md 或 .protocol/docs/agents/skills/*/SKILL.md 的標題逐字>
```

一節一行，可以多行；沒有對應規則就寫 `Rule: none`，那本身是訊號（規則書漏了這個情況）。
位址是 `CLAUDE.md` 的 `##`／`###` 標題文字逐字，不是行號或發明的規則 ID——行號會動，
標題不會。`.protocol/tools/rule_anchor_scan.py` 掃所有還沒關的票，列出 `Bounces: ≥ 1` 但最後一段
Review 沒有這行、或這行指到的標題找不到的票，`board.py` 冷啟動印它的輸出。

理由見稽核：[第二輪拆分 05：② 審票的最低動作](../refs/cross-session-decisions-audit.md#second-split-05)。

### 「驗證的 commit」與「改動的 commit」要分開寫（2026-08-11，`session-workflow/issues/70` 的審票者）


**所以兩個都寫**：`驗證的 commit`（HEAD，可能是 merge）與 `改動的 commit`（feature commit）。
審票者要查「既有檔案有沒有被動到」時看的是後者。

**而「改動的 commit」不可以是 merge commit**（2026-08-13 補，因為它第二次出現）：
**兩個欄位可以相同，但「改動的」那一個必須是 feature commit。**

理由見稽核：[第二輪拆分 06：「驗證的 commit」與「改動的 commit」要分開寫](../refs/cross-session-decisions-audit.md#second-split-06)。

### Resolution 不可以承諾未來的驗證（2026-08-11，`plan-detail-honesty/issues/05`）

> **要嘛驗證數字就在這一份 Resolution 裡，要嘛這張票還沒做完。**
> 「我補完之後會再跑一次 `make verify`」等於「還沒跑」，**而它讀起來像已經跑了。**

理由見稽核：[第二輪拆分 07：Resolution 不可以承諾未來的驗證](../refs/cross-session-decisions-audit.md#second-split-07)。

### 審票者可以改「純註解、零行為變更」的一行（2026-08-12，同一個缺口的第三次）


**所以開一個窄的例外,而它的邊界是可檢查的**:

```
審票者可以直接改      純註解／docstring／散文，且 git diff 濾掉註解與空行之後是空的
審票者不可以改        任何會改變行為的東西，包含測試的斷言、fixture、判準
兩種都要             在 Review 裡逐字寫出改了什麼、為什麼那不是行為變更
```


**不涵蓋的一格,明寫**:如果那段註解**就是被審的東西**
（例如一張票的內容是「把某條規則寫進 docstring」）,那它是行為,審票者不動。

理由見稽核：[第二輪拆分 08：審票者可以改「純註解、零行為變更」的一行](../refs/cross-session-decisions-audit.md#second-split-08)。

### 審票通過 ≠ 可以關（三輪加寬，2026-08-12／13）


```
審票通過，Resolution／Review 都沒有待裁決              → needs-close    / decider
審票通過，但票上仍有待裁決（任何一方寫的）                → needs-triage   / decider
那個待裁決被裁完之後，裁決沒生出工作，那輪實作已審過      → needs-close    / decider
那個待裁決被裁完之後，裁決生出了工作                    → ready-for-agent / push / implement
那個待裁決被裁完之後，裁決沒生出工作，那輪實作沒人審過    → needs-review   / push / review
審票不通過（Bounces < 2）                             → ready-for-agent / push / implement（Bounces +1）
審票不通過（Bounces >= 2）                            → needs-triage   / decider / close
關票時發現實作缺漏，裁決退回實作（Bounces +1，加完 < 2）  → ready-for-agent / push / implement
關票時發現實作缺漏，Bounces +1 之後 >= 2               → needs-triage   / decider / close
```

理由見稽核：[第二輪拆分 09：審票通過 ≠ 可以關](../refs/cross-session-decisions-audit.md#second-split-09)。

### ③ 分流：Resolution 裡有沒有「只列不裁」

```
有「只列不裁」／落差那一節 → needs-triage / Owner: decider
沒有                      → needs-review / Owner: push（或 decider）
```


判準是使用者提的區分：**人類團隊的 code review 針對程式碼品質；需求端的定義還是回上層。**

| 程式碼品質（同儕審得動） | 需求端定義（非上去不可） |
|---|---|
| 恆真的斷言 | 某個 payload 的形狀要不要動 |
| Resolution 的事實陳述不成立 | 一個 summary 要不要留 |
| 驗證掛錯 commit | 新增欄位算不算違反「不要改 API」 |
| | 刪掉一個常數之後，規則書那條沒有落腳點 |

**`needs-triage` 的收件人不變，也不套輪替**——需求端問題只有一個收件人，那是裁決端的定義。


理由見稽核：[`issues/27` 的前提沒有撐住它自己的資料集](../refs/cross-session-decisions-audit.md#issues/27-的前提沒有撐住它自己的資料集)、[紅利：`needs-review` 從此只有一個意思，所以那個「不成立」的檢查成立了](../refs/cross-session-decisions-audit.md#紅利needs-review-從此只有一個意思所以那個不成立的檢查成立了)、[為什麼是同儕而不是裁決端（`session-workflow/issues/27`）](../refs/cross-session-decisions-audit.md#為什麼是同儕而不是裁決端session-workflow/issues/27)、[三條操作細則：**一個無效的實驗，輸出跟一個有效的實驗一模一樣**（`session-workflow/issues/43`）](../refs/cross-session-decisions-audit.md#三條操作細則一個無效的實驗輸出跟一個有效的實驗一模一樣session-workflow/issues/43)、[審票通過 ≠ 可以關：三輪加寬的理由](../refs/cross-session-decisions-audit.md#審票通過-≠-可以關三輪加寬的理由)、[這條改動要能被撤回，所以記一週](../refs/cross-session-decisions-audit.md#這條改動要能被撤回所以記一週)、[當這張票要改的東西就是票的傳輸機制](../refs/cross-session-decisions-audit.md#當這張票要改的東西就是票的傳輸機制)。

理由見稽核：[第二輪拆分 10：③ 分流](../refs/cross-session-decisions-audit.md#second-split-10)。

## 裁決端的對稱義務：自己的決定自己開票

**規則：寫下一個約束程式行為的決定時，同時開票，不要靠對方發現。**
判準是一句話——**「這個決定要成立，程式需要跟現在不一樣嗎？」** 要，就開票。
決定寫在哪份文件裡不影響這一條；文件不會執行自己。

**那張票可以很短。** 三行就夠：標題、一句「這個決定需要程式跟現在不一樣」、指向那個 commit。
機制分析與唯讀量測是**發現缺陷**時才需要的東西。票的價值在於它進得了 `QUEUE.md`、
冷啟動撿得到、不會因為沒人在聽就消失——不在於它有多長。

**在 commit 訊息裡點名是禮貌，不是替代品。** 弱形式（訊息裡寫一句「這需要有人接」）
成本接近零，值得做；但它的正確性**依賴對方掛著 HEAD 監聽**，而那是保險。
一旦弱形式變成常態，拆掉保險就會安靜地破壞正確性——**協定不可以依賴保險**。

**連帶一條**：commit 訊息要說「改了什麼、為什麼」。這不只是留紀錄——
實作端那側是**讀訊息**而不是讀 diff 來判斷「這件事關不關我的事」的
（2026-08-07 實測：六次醒來、每次 1–2 個工具呼叫、沒有一次需要讀 diff）。
訊息退化成 `docs: update state` 的那一天，對方每次醒來的成本會跳一個量級。

理由見稽核：[第二輪拆分 11：裁決端的對稱義務](../refs/cross-session-decisions-audit.md#second-split-11)。

## 票是被**推**出去的（2026-08-15 起，P4 把這一條整個翻過來）


**現在的機制是**：票躺在 git 裡、header 寫著 `Owner: push`，
而**有人打一條指令，當場長出一個一次性 session 去做那一階段**：

```bash
./.protocol/tools/push_one.sh <票> implement --agent claude
```

理由見稽核：[第二輪拆分 12：票是被推出去的](../refs/cross-session-decisions-audit.md#second-split-12)。

### 但有一件事沒有翻過來，而它是這一節現在真正的內容

**未啟用背景服務時，沒有任何東西會自動啟動第一棒；啟用 `./.protocol/tools/services.sh start` 後，由 `push_driver.py --watch` 依 `Owner: push`、`After:`、`Touches:` 與額度自動派工。**

```
SessionStart          只列出狀態簡報（刻意不在開場花錢起棒）
push_driver.py        --watch 常駐自動派工 ready-for-agent（Owner: push）、續接 review，並救援
                      「Owner: push、沒有活著的 run、header 沒被路由」的擱淺 run
```

**核心原則沒變——「不要有一個排程器替你決定要做什麼」**：只有人或裁決端把票寫好並路由成 `ready-for-agent / push`，派工器才會推進它。

### 這條仍然是評估外部框架的問題，只是問法變了

先前問的是「它是拉還是推」。**現在要問的是「誰決定要開始」**：
`bd ready` 是你去問哪些 task 解除依賴了——**那仍然相容**，因為它不會自己叫起任何東西。
**不相容的是「scheduler 到時間就派工」**：那時決定開始的是排程器，不是人。


理由見稽核：[為什麼翻過來：舊判準買到的東西，在只剩一個位址時買不到](../refs/cross-session-decisions-audit.md#為什麼翻過來舊判準買到的東西在只剩一個位址時買不到)。

## 通知不是機制


- 監聽要寫成**持續**的迴圈（過濾 `Status: needs-triage` 與 `Owner: <自己>`），不是一次性檢查。
- 但**協定的正確性不依賴它** —— 票在 git 裡，下一個 session 冷啟動時從
  `.scratch/QUEUE.md` 照順序讀就會撿到，不會因為沒人在聽而遺失。

理由見稽核：[第二輪拆分 13：通知不是機制](../refs/cross-session-decisions-audit.md#second-split-13)。

### 用阻塞，不要用輪詢（現改由 `services.sh` 託管）

```bash
./.protocol/tools/services.sh start             # 常駐服務管理 telegram 與 remote_chat，session 本身不再掛 watcher
```

**收件匣與 Telegram 都已不需要在互動 session 內掛任何背景監聽**：收件匣由 `decider_loop`／`stop_gate.sh` 處理；Telegram 由 `services.sh` 常駐的 `telegram_watch.sh` 阻塞 long poll 收訊，並由 `remote_chat.py` 作為唯一消費者處理待辦訊息、經 `land.sh` 落地。
（若手動單獨使用阻塞式監聽，記住阻塞式是一次性的，exit 後需重掛。）

**QUEUE 與票 header 的一致性不放進喚醒條件**，改成**醒來時順手跑一次
`.protocol/tools/check_queue.py`**。理由：對方改一張票的狀態與搬動 QUEUE 的列是兩個動作，
把不一致當喚醒條件就會在那兩個動作之間誤報 —— 這正是舊監聽 v2 踩過的中間態誤報。
一致性是**提交／合併前的閘門**，不是通知。

判斷「這張票是不是給我的」**只讀 header 的兩行**（`.protocol/tools/internal/inbox_scan.py`）。


理由見稽核：[用 `&` 掛的 watcher 會被 harness 漏掉，而閘門偵測不到（2026-08-13，量到八次）](../refs/cross-session-decisions-audit.md#用-&-掛的-watcher-會被-harness-漏掉而閘門偵測不到2026-08-13量到八次)、[要驗路由：用測試，不要拿真的 `.scratch/` 當試驗場（這條不變式已經有五個成員）](../refs/cross-session-decisions-audit.md#要驗路由用測試不要拿真的-.scratch/-當試驗場這條不變式已經有五個成員)、[到三個以上要開合併鎖](../refs/cross-session-decisions-audit.md#到三個以上要開合併鎖)。

理由見稽核：[第二輪拆分 14：用阻塞，不要用輪詢](../refs/cross-session-decisions-audit.md#second-split-14)。

## 位址與指派（P4 之後）


理由見稽核：[第二輪拆分 15：位址與指派](../refs/cross-session-decisions-audit.md#second-split-15)。

### 規則：位址是寫上去的，不是搶來的

**`Owner:` 只有兩個合法值**（P4，2026-08-15 起）：`decider` 與 `push`。

```
Status: ready-for-agent
Owner: push
Stage: implement
```

`decider` 是**人（或常駐 session）的位址**，`push` 是**「下一棒由鏈接手」**。
`inbox_scan.py` 對 `Owner:` 做精確比對，而回合結束時 `stop_gate.sh` 自己讀它。

理由見稽核：[第二輪拆分 16：規則：位址是寫上去的](../refs/cross-session-decisions-audit.md#second-split-16)。

### 要用 PUSH 跑的票，開的時候就寫 `Owner: push`

**不是美觀問題，是機制問題**（`push-lifecycle/issues/05` 的 Decision 二）：
擱淺救援的判準是連言，第一條就是 `Owner` 必須是 `push`。
**一張寫著 `decider` 的票，如果那一棒在 commit 之後、路由之前死掉，掃描刻意不會救它**
——因為「指名給某個位址的票」不該被鏈搶走。

理由見稽核：[第二輪拆分 17：要用 PUSH 跑的票](../refs/cross-session-decisions-audit.md#second-split-17)。

### 沒有人在線的時候

**照樣開票、照樣寫 `Owner: decider`。** 票進 `QUEUE.md`，
**`decider_loop` 或下一個接手裁決租約的 session 會撿到**——當 `decider_loop` 沒在跑時，`session_role.py` 透過 `decider.pid` 先到先得讓第一個乾淨的新 session 成為 `decider`（第二個自動退成 `implementer`）。

**所以「先有人活著才開票」那條義務要讀成「先有人活著才期待被叫醒」**，
不是「沒人在線就不要開票」。該記的決定當下就要落檔，
**「現在沒人可以派」不是把它留在對話裡的理由。**

### 開工前要不要看誰在跑

**只寫程式、不碰票的 session 不需要這一段**——它要知道的是「有沒有別人正在這個 repo 動手」，
而 `git worktree list` 加 `git log --oneline -10` 就答得了。

**碰票的 session 在 P4 之後也只剩一件事要看，而它不是機制**：

```bash
./.protocol/tools/roster.py     # 現在有哪些 client session 在跑，以及各自的角色依據
```

**它不再回答「誰在崗」**——沒有槽就沒有那個問題。
**「同時只能有一個裁決端」由 `session_role.py` 機械把關**：`decider_loop` 在跑時，未明示角色的互動 session 一律退成 `implementer`；`decider_loop` 沒跑時，`decider.pid` 採先到先得單例，第二個 session 自動是 `implementer`。要明確禁止某個 session 收票仍可給它 `SESSION_ROLE=implementer`。
（完整說明見 `decider-role.md`「同時只能有一個」。）

理由見稽核：[第二輪拆分 18：開工前要不要看誰在跑](../refs/cross-session-decisions-audit.md#second-split-18)。

### 指派帶來的義務（P4 之後剩兩條）

- **「派給誰」現在是「用哪個 agent」，而它是使用者的決定**
  （`push-lifecycle/issues/06` 的 Decision 三）：`--agent claude`、`--agent codex` 或 `--agent agy`，
  由使用者在對話裡指定（留空時依當前角色政策與額度選派），**裁決端在票裡記一行**（誰指定的／何時／為什麼）。
  票頭固定偏好與人工當次 CLI 授權的邊界、跨階段重選及無候選等待，依 [dispatch](skills/dispatch/SKILL.md#派工參數)。
- **負載平衡不再是裁決端的工作**——沒有槽可以平衡。取而代之的是**成本與牆鐘**：
  一棒 Claude 上限 $6／1800 秒、Codex 上限 1800 秒、Agy 上限 1800 秒牆鐘，而**同時叫起幾棒是叫的人（或 `push_driver` 上限）決定的**。

理由見稽核：[第二輪拆分 19：指派帶來的義務](../refs/cross-session-decisions-audit.md#second-split-19)。

### 沒有改變的事

worktree、`--ff-only`、`make verify`、`check_queue.py` 當合併前閘門、
`QUEUE.md` 當冷啟動入口——**這些跟人數無關**，多人模式只換了 `Owner:` 的語意。
另外 `QUEUE.md` 的搬列一律由關票端透過 `./.protocol/tools/close_ticket.sh`（或 `close_reproduced.py`）執行，不要手改或代勞：
那張表的列是票的平行摘要，多方同時編輯同一批長行正是「已結案的列安靜復活」的成因。


理由見稽核：[本協定在官方分類裡是「Shared State 為主的混合」](../refs/cross-session-decisions-audit.md#本協定在官方分類裡是shared-state-為主的混合)。

## 為什麼票檔而不是對話

`context` 有限，壓縮一定會發生。**壓縮打到時，只存在對話裡的結論就消失了。**
票檔是對抗這件事的機制：任何活過這個 turn 的結論，在得出的那一刻就落檔。

理由見稽核：[第二輪拆分 20：為什麼票檔而不是對話](../refs/cross-session-decisions-audit.md#second-split-20)。

## 入場費

每個新 session 在動手前要吞 `CLAUDE.md` + `QUEUE.md` + spec + 票。這是**固定成本**，
所以派工的粒度要夠大：**一整張票（讀碼 → 紅燈 → 實作 → `make verify` → 合併）才划算**，
turn 內查得完的事用 subagent，不要為此開新 session。

連帶：`QUEUE.md` 會隨結案累積而膨脹，而新 session 付了大半用不到。
已結案的段落應定期挪到 `QUEUE-archive.md`。

## 延後的決定與觸發條件（工作流）

**每一條都寫了「什麼時候重新拿出來」。沒有觸發條件的延後就是遺忘。**
接手裁決端的 session 讀這張表，就知道有哪些工作流層級的事在等，以及在等什麼。

領域的延後決定留在各自 repo 的領域狀態檔，兩張表不要合併。



理由見稽核：[為什麼「裁決端自動生成 session」被否決（2026-08-08）](../refs/cross-session-decisions-audit.md#為什麼裁決端自動生成-session被否決2026-08-08)。

理由見稽核：[第二輪拆分 21：延後的決定與觸發條件](../refs/cross-session-decisions-audit.md#second-split-21)。

## 審票者自己改了東西的時候(2026-08-10,Codex 下對了一個 Claude session 沒下的判斷)

**規則的核心不是「審完就結」,是「做完最後一筆改動的人不審自己的改動」**
——那就是「關票的永遠是別人」這句話的內容。


**規則寫成一句**:

> **審票時只要動了一行,你就變成實作端,route 就是 `needs-review` / 下一棒。**
> 只有「一個字都沒改、只是確認」才寫 `needs-close` / `decider`。


**裁決端的動作**:收到 `needs-close` 時**先看那個人有沒有改東西**
(`git log --oneline master..<他的分支>`,或票裡的 Review 段有沒有寫「我改為」)。
有 → 退回 `needs-review` / 下一棒,**不要因為自己覺得改動很小就關掉**。

理由見稽核：[第二輪拆分 22：審票者自己改了東西的時候](../refs/cross-session-decisions-audit.md#second-split-22)。

