# 這套東西現在長什麼樣：一次性 session 做一階段，票在 git 裡

**這份是給人看的說明書。** 它回答三個問題：**東西怎麼流動、誰在什麼時候被叫起來、
以及為什麼是這個形狀而不是別的。** 操作細節在 `cross-session-decisions.md`。

**2026-08-15 起這是唯一有效的架構說明。** P4（`push-lifecycle/issues/07`）之前的版本
——四個常駐 session、三個實作端槽、`inotifywait` 等票——已經**整個刪掉**了，
封存在協定原始碼 repo 的 `docs/agents/legacy/2026-08-11-ARCHITECTURE-pull-era.md`
（**不隨協定投放，只在原始碼 repo 裡**——見 `issues/109`）。
那份仍然值得讀（它的量測是真的，而且它解釋了為什麼會走到這裡），
**但它描述的機制已經不存在**。

所有數字都是 2026-08-15 在本 repo 量的。

---

## 0. 三十秒版本

**沒有常駐的 worker，沒有槽位，沒有人在等工作。**

一張票是 repo 裡的一個 markdown 檔案，前三行就是它的狀態：

```
Status: ready-for-agent
Owner:  push
Stage:  implement
```

有人（你、或一個 session）打一條指令，**當場長出一個一次性 session** 去做那一個階段。
它做完就 commit、把那三行改成下一個階段，然後**死掉**。
它的死亡本身就是交棒訊號——因為下一棒是由**已經 commit 的 header** 啟動的，不是由它說「我做完了」。

```bash
./tools/push_one.sh <票> implement --agent claude
```

**一句話定位**：**工作不是被領走的，是被推出去的**；而**唯一活著的東西是 git**。

---

## 1. 一張票的一生（流程圖）

```mermaid
flowchart TD
    A["人 或 session 開票<br/><code>new_issue.sh</code>"] --> B{"需要裁決嗎"}
    B -- "是" --> C["<code>needs-triage / decider</code><br/>寫 ## Decision"]
    B -- "否" --> D
    C --> D["<code>ready-for-agent / push / implement</code>"]
    D --> E["<b>有人打一條指令</b><br/><code>push_one.sh 票 implement</code>"]
    E --> F["一次性 session：implement 棒<br/>做事 → commit → 改 header"]
    F --> G["<code>needs-review / push / review</code>"]
    G -- "同一個行程 exec 下一棒" --> H["一次性 session：review 棒<br/>審 → 可能修 → 改 header"]
    H --> I["<code>needs-close / decider / close</code>"]
    I --> J["常駐 session 回合結束時<br/><b>被閘門擋住</b>，讀到這張票"]
    J --> K["讀 Resolution 與 Review<br/>重跑測試、跑反向突變"]
    K -- "站得住" --> L["<code>close_ticket.sh</code><br/><code>resolved / closed</code>"]
    K -- "有落差" --> C

    style E fill:#fde,stroke:#c39
    style J fill:#def,stroke:#39c
    style L fill:#dfd,stroke:#3a3
```

**三個顏色是三種「誰在動」**：粉紅是**唯一需要人（或編排器）主動打的一步**，
藍色是**閘門把票塞到你面前**，綠色是**關票**。中間 `implement → review` 那一段是自動的。

---

## 2. `Status:` 的狀態機

**票只有這幾個合法狀態，而轉移不是隨意的。**

```mermaid
stateDiagram-v2
    [*] --> draft: new_issue.sh
    draft --> needs_triage: 內容寫完
    needs_triage --> ready_for_agent: 裁決端寫 ## Decision
    needs_triage --> ready_for_human: 這是使用者的決定
    ready_for_human --> ready_for_agent: 使用者答了
    ready_for_agent --> needs_review: 做完最後一筆改動
    ready_for_agent --> needs_triage: 實作遇規格落差
    needs_review --> needs_close: 審過通過
    needs_review --> ready_for_agent: 審票退回實作
    needs_review --> needs_triage: Resolution 有「只列不裁」
    needs_close --> resolved: close_ticket.sh
    needs_close --> ready_for_agent: 關票前發現落差
    ready_for_agent --> wontfix: 決定不做
    resolved --> [*]
    wontfix --> [*]

    note right of draft
        draft 不會叫醒任何人
        （issues/39）
    end note
    note right of ready_for_human
        閘門不擋這個狀態
        ——那是刻意的逃生門
    end note
    note right of needs_close
        關票的是第三個人
        寫的人、審的人都不行
    end note
```

**三條規則從這張圖讀得出來，而它們是整套治理的核心**：

1. **做完最後一筆改動的人不可以寫 `resolved`。** 只能寫 `needs-review`。
2. **審過通過的人也不能關。** 他寫 `needs-close`。
3. **`ready-for-human` 是唯一不會被閘門擋的未結狀態**——需要你決定的東西不該一直吵你。

理由是一次實際事故：一張票的 Resolution 誠實完整，**同時包含與 Decision 相牴觸的事實**，
而 header 已經是 `resolved`——**於是那個落差沒有被任何機制送到任何人面前**。
**無條件路由勝過有條件判斷。**

---

## 3. 一條 PUSH 鏈實際發生了什麼（時序圖）

這是 2026-08-15 00:11 真的跑過的那一條（票 `push-lifecycle/issues/08`）：

```mermaid
sequenceDiagram
    participant U as 你 / 編排 session
    participant P as push_one.sh
    participant L1 as implement 棒<br/>(一次性)
    participant G as push_stop_gate.sh
    participant L2 as review 棒<br/>(一次性)
    participant Git as git (master)

    U->>P: push_one.sh 票 implement --agent codex
    P->>P: flock 票×階段（第二次呼叫會大聲失敗）
    P->>P: 記 .record「started run=… agent=codex」
    P->>L1: 叫起，注入 prompt 與 Stop hook
    L1->>Git: commit 工作
    L1->>Git: 把 header 改成 needs-review / push / review
    L1->>G: 想結束回合
    G->>Git: 讀 master 上的 header
    G-->>L1: 已路由 → 放行
    L1-->>P: exit 0（wall=583s）
    P->>P: 記 .record「finished exit=0 wall=583 agent=codex tokens…」
    P->>Git: 讀 committed header：Owner=push, Stage=review
    P->>L2: exec 自己，接第二棒（同一個行程）
    L2->>Git: 審、修、commit
    L2->>Git: header → needs-close / decider / close
    L2-->>P: exit 0（wall=359s）
    Note over P: Owner 不再是 push → 鏈到此為止
    P->>U: 結束
```

**四件事值得指出來**：

- **鏈是由 committed header 驅動的**，不是由那一棒說「我做完了」。它死在半路就沒有下一棒——
  **而那是對的**：沒有 commit 就沒有東西可以接。
- **`flock` 鎖的是「票 × 階段」**，所以同一階段不會有雙胞胎，而不同票可以同時跑。
- **`exec` 是刻意的**：上一棒的鎖必須先消失，下一棒才拿得到。
- **閘門擋的是「想結束但沒有 commit／沒有路由」**，以及「想把票結案」——
  `implement`／`review` 棒寫 `Status: resolved` 都會被擋下來並記一行 `refused:`；
  判準是「這個 run 是不是 `close` 棒，且不在 BASE 的 `Actor:` 裡」
  （`session-workflow/issues/174`），不是單看 `$STAGE`——`close` 棒才可以。

---

## 4. 三個閘門，各自守什麼（這是最容易搞混的一節）

```mermaid
flowchart LR
    subgraph 常駐["常駐 session（你、Codex CLI）"]
        S1["回合結束"] --> SG["stop_gate.sh"]
        SG --> SG1["指名給 decider 的票<br/>needs-triage / needs-review / needs-close"]
        SG --> SG2["Telegram poller 沒掛上"]
        SG --> SG3["票改了但沒 commit"]
    end
    subgraph 一次性["PUSH 的一次性 session"]
        S2["回合結束"] --> PG["push_stop_gate.sh"]
        PG --> PG1["沒 commit 就想結束"]
        PG --> PG2["想把票結案<br/>（resolved / wontfix / closed）"]
    end
    subgraph Codex側["Codex 的分流"]
        CD["codex_stop_dispatch.sh"] -- "有 CLAUDE_PUSH_TICKET" --> PG
        CD -- "沒有 marker" --> SG
    end
```

| 閘門 | 判準 | 為什麼要分開 |
|---|---|---|
| `stop_gate.sh` | 這個 session 的角色是不是 `decider` | 它服務**常駐**的人：把票塞到你面前 |
| `push_stop_gate.sh` | 環境變數 `CLAUDE_PUSH_TICKET` 在不在 | 它服務**那一棒**：不准半途而廢、不准自己結案 |
| `codex_stop_dispatch.sh` | 同上那個 marker | Codex 兩種身分都會用，而 hook 只能掛一個 |

**兩個閘門不可以合併**，理由是它們的規則互斥：PUSH 的 prompt 明寫「不要掛 watcher、不要認領槽位」，
而合併會讓常駐 session 開始被 PUSH 的規則擋。

---

## 5. 為什麼是這個形狀（四個設計決定）

### 5.1 **工作被推出去，不是被領走**——**而這一條是反過來的**

**先前的架構逐字寫著「票是被拉的，不是被推的」**，理由是身分推導要從行程祖先鏈往上找 client。
**P4 把它整個翻過來了**，而翻轉的理由是量到的成本：

```
維持四個常駐 session 的機制        inbox_watch.sh 721 行 + 槽位認領 + 在崗判定 + roster 的一半
它產生的票                        session-workflow 66 張，其中 17 張在問同一個問題（誰在崗）
它的測試                          協定測試 11% 的條數，71% 的 make verify 牆鐘
```

**「拉」買到的是「參與者先存在、自己選擇去看」，而那個性質在只剩一個位址時買不到任何東西。**
現在的形狀是：**沒有人在等，需要工作的時候才長出一個**。

### 5.2 **結論落檔，不回傳**（這一條沒變）

任何要活過這個 turn 的結論，**在得出的那一刻就寫進票檔並 commit**。
判準：**只送回呼叫者 → 用 subagent 或 `Workflow`；要送到別人、或要活過呼叫者 → 開票。**

**在 PUSH 底下這條變得更硬**：一棒死掉之後**沒有任何 context 留下來**，
它唯一的遺產就是 commit 與 header。

### 5.3 **關票的永遠是第三個人**（這一條沒變，而 PUSH 讓它自然成立）

寫的人、審的人、關的人是**三個不同的 context**——在 PUSH 底下前兩個是兩個一次性 session，
第三個是常駐的裁決端。

**而第三步不是蓋章，今天有量到**：

```
34   review 棒自己跑了兩發突變並回報通過，而關票時跑驗收指定的那一發 → **它活著**
06   Resolution 說「已寫進正文」→ 正文沒有動
08   review 棒誠實寫「找不到 .record 的 agent=codex 行」→ 那是它結構上看不到的東西
```

### 5.4 **落差只列不裁**（這一條沒變）

**可以不服從，但不可以安靜地自行調整。** 把落差寫成問題 append 在票底、
header 改成 `needs-triage`／`decider`、commit，**然後繼續做不受影響的部分，不要停等**。

自我檢查一句話：**如果你的改動讓數字變好看了，而沒有任何人做過那個決定，你就正在違反這一條。**

---

## 6. 誰可以當編排器：**任何人**

```
push_one.sh      grep 角色／身分檢查 → 0
push_driver.py   同上 → 0
push_stop_gate.sh 判準是 marker 在不在，**它擋的是那一棒，不是叫起它的人**
close_ticket.sh  **也沒有角色檢查**，它只檢查票的狀態必須先是 needs-close
```

**所以 `decider` 是一個位址，不是一種權限。** 誰都可以打 `push_one.sh`，包括：

| 誰 | 打什麼 | 誰執行 |
|---|---|---|
| 你 | `push_one.sh 票 implement` | Claude 的一次性 session |
| 一個 Claude session | `push_one.sh 票 implement --agent codex` | Codex 的一次性 session |
| **一個 Codex session** | `push_one.sh 票 implement --agent claude` | Claude 的一次性 session |

**閘門是用 `--settings`（Claude）或 `.codex/hooks.json`（Codex，讀 repo 根目錄）注入的，
與呼叫者的環境無關。** `push_one.sh` 在跑一棒 codex 之前把這個檔案現生
（`session-workflow/issues/121` 驗過機制：codex-cli 0.147.0 的 `hooks` feature 預設開啟，
`.codex/hooks.json` 的 PreToolUse 收到的 payload 形狀與 `kill_guard.sh`／
`pipeline_guard.sh` 已經在解析的一樣，`hookSpecificOutput.permissionDecision:"deny"`
真的會擋下指令）——PreToolUse 掛 `kill_guard.sh`、`pipeline_guard.sh`，
Stop 掛 `codex_stop_dispatch.sh` → `push_stop_gate.sh`。
**`push_write_guard.sh` 沒有跟著掛**：它的 matcher 是 Claude Code 自己的工具名
（`Write|Edit|MultiEdit|NotebookEdit`），而 codex 的 PreToolUse 目前只對 shell 指令觸發
——掛一個永遠不會觸發的 matcher 比不掛更危險，所以 codex 這一側的檔案編輯目前沒有對應守衛。

**唯一還需要宣告的情境是反過來的**：`SESSION_ROLE=implementer` 讓一個 session
**不要**收到票（例如你只是想聊天，或它正在當編排器）。
不宣告的話，`session_role.py` 的 fallback 就是 `decider`——**任何乾淨的新 session 都收得到票**。

---

## 7. 沒有人在的時候誰撿擱淺的票

**一棒可能死在「已經 commit、還沒路由」之間**（撞到預算或牆鐘上限）。那時：

```
push_driver.py --run-one     從鏈尾被叫起，撿起「Owner: push、沒有活著的 run、header 沒被路由」的票
                             **連言，三個都要成立**——只問「是不是擱淺」會把指名給位址的票搶走
SessionStart                 **只列出，不啟動**（刻意的：開場自動叫起東西會在你只想看一眼時花掉額度）
```

**所以「第一棒」永遠是一個刻意的動作，而「後續棒」是自動的。**

---

## 8. 傳輸層：兩個 POSIX 原語，零個框架

```
git      票的傳輸與歷史。「誰在什麼時候改了哪一行」是免費的
flock    票×階段的去重、票號配發的原子性
```

**沒有 broker、沒有資料庫、沒有長駐服務、沒有 message bus。**
P4 之後連 `inotifywait` 都不需要了——**沒有人在等，所以不需要等待原語。**

**這個選擇有一個常被低估的後果**：**協定的狀態可以用 `git log` 稽核**。
「那件事當初是怎麼決定的」永遠有答案，而且是原文。

---

## 9. 成本：兩種單位，不可換算

```
Claude 的一棒    有金額上限（--max-budget-usd，預設 6.00）
                 實測：implement $3.0258 / 44 turns / 516s，review $3.0474 / 48 turns / 640s
                 （兩棒都撞到上限，所以真實工作時間更長）
Codex 的一棒     **沒有金額**，界線是牆鐘（timeout 900 秒）
                 實測：implement 583s、review 359s，兩棒都沒撞到界線
                 input 5.54M tokens（其中 cached 5.35M，96%）· output 24.7k
```

**唯一可比的是牆鐘**（942 vs 1156 秒）。金額與 token **不可以放在同一段**，
而 `board.py --stats` 已經分成兩段（`session-workflow/issues/82` 的裁決）。

---

## 10. 它對 harness 的唯一硬需求

> **session 嘗試結束回合時要能執行一個閘門，而那個閘門必須能「要求 session 繼續」，
> 不能只能「通知」。**

**這是唯一一條 MUST，而 P4 之後它變成唯一的送達機制**——先前還有 watcher 這條路，現在沒有了。
一張票要送到一個閒著的常駐 session，靠的**只有**它試圖結束回合時被擋下來。

其餘全部可以降級：`SessionStart` 的 brief 沒有的話冷啟動讀 `QUEUE.md`；
worktree 沒有的話退回單 session；Telegram 沒有的話只剩終端一個通道。

---

## 11. P4 之後量到的（與 2026-08-12 凍結的基準並列）

```
                      基準（PULL）        現在（PUSH）
make verify WALL      195.20 s            **89 s**          −54%
後端測試              2695 / 177.09s      2675 / 74.51s     每條成本 2.4 倍改善
roster.py             1080 行             405 行
stop_gate.sh          391 行              245 行
常駐 session 需求      4 個（1+3）         **0 個**（要有人在才收得到票，但不必是特定的人）
合法的 Owner:         decider + 3 個槽     **decider · push**
```

**測試數幾乎沒變（−20），而牆鐘減半**——降的不是「測試變少」，是那些每條都 spawn 子行程
並等寫死超時的協定測試被刪掉了。

---

## 12. 它不擅長什麼

**① 大規模平行輸給 `Workflow`。** 要同時展開三十個 agent 做審查或遷移，用確定性 fan-out。

**② 裁決仍然是瓶頸，而且是設計上的。** 所有落差都路由到同一個位址。
**加執行者不會變快**——執行那一頭本來就沒有阻塞。

**③ 維護這套工具本身會吃成本，而它是可指名的。** 所以協定裡有一條節制規則：
**開票之前先問「這是不是某個已知不變式的推論」**——是的話去補那條不變式的守衛，
不要修第 N 個症狀。

**④ 一棒的品質取決於它讀到什麼。** 它沒有你的 context，只有票、`CLAUDE.md` 與 repo。
**票寫得含糊，那一棒就會照含糊的做**——而它不會回頭問你，它會做完然後死掉。

---

## 13. 想深入的話

| 想知道 | 去哪 |
|---|---|
| 怎麼操作（路由、審票、指派） | `cross-session-decisions.md` |
| 裁決端這個角色怎麼運作 | `decider-role.md` |
| 票檔格式與 `Status:` 的值 | `issue-tracker.md`、`triage-labels.md` |
| 遷移的完整計畫與每一階段的量測 | **docs/plans/2026-08-12-push-lifecycle-migration.md**（留在上游那個 repo，沒有跟著搬） |
| P4 到底刪了什麼、為什麼那三個工具留下來 | **.scratch/push-lifecycle/issues/07-delete-the-pull-half.md**（同上，留在上游） |
| **P4 之前是什麼樣子、為什麼要換** | `docs/agents/legacy/2026-08-11-ARCHITECTURE-pull-era.md`（**只在協定原始碼 repo 裡，不隨協定投放**——`issues/109`） |
| 移植（**注意：那份是 PULL 時代的，要重新清點**）| `docs/agents/legacy/2026-08-11-PORTING-pull-era.md`（同上，只在原始碼 repo 裡） |
