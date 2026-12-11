# 這套東西現在長什麼樣：一次性 session 做一階段，票在 git 裡

**這份是給人看的說明書。** 它回答三個問題：**東西怎麼流動、誰在什麼時候被叫起來、
以及為什麼是這個形狀而不是別的。** 操作細節在 [`.protocol/docs/agents/cross-session-decisions.md`](cross-session-decisions.md)。

**2026-08-15 起這是唯一有效的架構說明（2026-12 更新至現行多模型＋常駐服務＋合併後驗證版本）。**
P4（`push-lifecycle/issues/07`）之前的 PULL 架構——四個常駐 session、三個實作端槽、`inotifywait` 等票——已經**整個刪掉**了，
封存在協定原始碼 repo 的 `docs/agents/legacy/2026-08-11-ARCHITECTURE-pull-era.md`
（**不隨協定投放，只在原始碼 repo 裡**——見 `issues/109`）。

---

## 0. 三十秒版本

**沒有常駐的 worker 槽位，每個執行階段都是一個無狀態的一次性 session（PUSH 棒）。**

一張票是 repo 裡的一個 markdown 檔案（`.scratch/<feature>/issues/NN-<slug>.md`），前三行就是它的狀態：

```
Status: ready-for-agent
Owner:  push
Stage:  implement
```

你可以手動打一條指令派出一棒，或用 `./.protocol/tools/services.sh start` 啟用常駐服務自動推進整條流水線：

```bash
./.protocol/tools/push_one.sh <票> implement --agent claude|codex|agy
```

每一棒在獨立的 `git worktree` 裡執行，做完小步 commit、跑覆蓋測試與反向突變（`mutate.sh`），
透過 `integrate.sh --post-merge` 併回 `master` 並改寫票頭，然後**結束死亡**。
它的死亡本身就是交棒訊號——下一棒永遠只看**已經 commit 的 header**。

同時，可選的背景服務（`services.sh`）把重複的人工步驟自動化：
- `push_driver.py`：依優先序、依賴（`After:`）、`Touches:` 模式（見 [protocol-config.md](protocol-config.md) 的 `touches_mode`）與各 CLI 額度（`agent_pick.py`）自動派工。
- `trunk_verify.sh --watch`：在背景對 `master` 跑全套 `make verify`，綠燈推進 `verified`，紅燈自動 `bisect` 找出 culprit。
- `decider_loop.py`：在無互動裁決端時自動檢查審票證據關票（`close_reproduced.py`）或呼叫一次性 `decider_turn.sh` 裁決。
- `remote_chat.py`：透過 Telegram 接收遠端指令並經 `land.sh` 序列化落地。
- `import_issues.py`（主力開發 repo 專用）：把消費者透過 `report_upstream.sh` 開出的上游 GitHub issue 收成本地 `needs-triage` 票，本地結案後自動關 issue，搭配 `publish_release.sh` 切版發佈。

**一句話定位**：**工作是被推出去的，狀態全部在 git 裡，寫／審／關永遠是三個獨立的 context。**（快車道預設自審自關是已知例外，見 §5.3）

### 規則、角色契約、程序與能力分層

啟動器先要求 session 讀對應角色契約，由契約界定權限與路由，再依情境載入程序 skill。
六個流程角色集中在 `.protocol/docs/agents/roles/`；裁決端互動操作手冊仍是
[`decider-role.md`](decider-role.md)，權限與事件分流入口則是 [decider 角色契約](roles/decider.md)。

```mermaid
flowchart TD
    L["啟動器<br/>push_one.sh / decider_turn.sh / remote_chat_turn.sh"] --> R
    G["全域規則書<br/>CLAUDE.md"] -- "共同不變式" --> R["流程角色契約<br/>implement / review / close / triage / decider / remote"]
    R -- "依事件或情境載入" --> S["程序 Skills<br/>如何執行與驗收"]
    R -. "依角色權限與任務需要委派" .-> C["能力型 Subagents<br/>build-to-spec / scout / chore"]

    style R fill:#e0e7ff,stroke:#4338ca,color:#1f2328,stroke-width:2px
    style S fill:#dcfce7,stroke:#15803d,color:#1f2328,stroke-width:2px
```

能力型 subagent 是可選的委派單位；是否可派由角色契約與啟動器工具權限決定。
角色、PUSH 階段、subagent 與 CLI 的區別見 [`vocabulary.md`](vocabulary.md#角色相關四個概念不要混用)；
啟動器的契約缺檔處理見 [`tools.md`](tools.md)。

---

## 1. 一張票的一生（流程圖）

```mermaid
flowchart TD
    A["人 / 互動 session / remote_chat<br/>開票 ./.protocol/tools/new_issue.sh"] --> B{"需要裁決嗎？"}
    B -- "是" --> C["needs-triage / decider<br/>decider_loop 或互動端寫 ## Decision"]
    B -- "否（規格已完整）" --> D
    C -- "需要人拍板" --> H0["ready-for-human / parked<br/>等使用者回覆"]
    H0 --> C
    C -- "等前置票或事實" --> H1["needs-info / parked<br/>條件滿足後升格"]
    H1 --> D
    C -- "裁完可做" --> D["ready-for-agent / push / implement"]

    D -- "未開工 Red 票：trunk 綠且 verified 含 culprit<br/>decider_loop 送結案判斷" --> I
    D -- "標準路徑：push_driver.py<br/>依額度選 claude / codex / agy" --> E["一次性 implement 棒<br/>worktree 實作 + mutate.sh 突變<br/>integrate.sh --post-merge 併回 master"]
    D -- "快車道（當場做完）<br/>take_ticket.sh + subagent_brief.sh" --> FT["build-to-spec subagent<br/>worktree 實作 + 呼叫者整合"]

    E -- "遇規格落差" --> C
    E -- "實作完成（L2+ 或例外清單）" --> G["needs-review / push / review"]
    E -- "實作完成（L1 且不在例外清單）" --> I
    FT -- "預設：自審自關（work-ticket 步驟 5）" --> L
    FT -- "改到例外路徑或使用者要求獨立審" --> G

    G -- "獨立第二雙眼睛<br/>push_one.sh review" --> R["一次性 review 棒<br/>重跑覆蓋測試 + 重跑突變寫 重現：行<br/>盲點檢查 + Rule: 行"]
    R -- "退回（Bounces +1，<2）" --> D
    R -- "退回達上限（Bounces >= 2）<br/>或有只列不裁" --> C
    R -- "審過通過" --> I["needs-close / decider / close"]

    E -. "合併後背景全套驗證" .-> TV["trunk_verify.sh --watch<br/>綠燈推進 verified / 紅燈 bisect culprit"]
    TV -. "改動已進 verified" .-> K

    I --> K["第三個 context：decider_loop / 裁決端<br/>close_reproduced.py 檢查審票證據（L1 驗 review_policy 並重跑突變）"]
    K -- "證據齊備且在 verified 內" --> L["close_ticket.sh<br/>resolved / closed"]
    K -- "未開工 Red 票已無待做事項" --> L
    K -- "未開工 Red 票仍有待做事項" --> D
    K -- "證據缺項或發現落差" --> C
    K -- "關票失敗且逐票 close 回合達上限" --> H0
    K -- "共用守衛 exit 6" --> CF["凍結關票路徑<br/>保留 needs-close；其他事件照常"]
    CF -- "無同名未結 Blocker 票" --> BF["一個 blocker- 回合<br/>開 Blocker + Origin 修復票"]
    BF --> D
    TV -. "verified 前進：重查共用守衛" .-> CF
    CF -- "守衛轉綠：解凍重試被擋票" --> I

    style E fill:#fde2e4,stroke:#b5179e,color:#1f2328,stroke-width:2px
    style R fill:#e0e7ff,stroke:#4338ca,color:#1f2328,stroke-width:2px
    style TV fill:#fef3c7,stroke:#b45309,color:#1f2328,stroke-width:2px
    style K fill:#dbeafe,stroke:#1d4ed8,color:#1f2328,stroke-width:2px
    style L fill:#dcfce7,stroke:#15803d,color:#1f2328,stroke-width:2px
```

回合上限、延後通知與恢復方式見 [工具手冊](tools.md#裁決回合上限與延後通知)。

未開工修紅票的自動退場條件見 [整合規則](integration.md#master-紅了只有驗證者報只有裁決端開票)，關票回合的逐項判斷見 [close-ticket](skills/close-ticket/SKILL.md)。

**圖中四個核心迴圈**：
- **粉紅／藍紫（PUSH 執行鏈）**：`implement` 與 `review` 各自是獨立的一次性 session，跨模型互審（預設不同於實作棒的 CLI），彼此不共享對話記憶。
- **淡黃（合併後驗證）**：`integrate.sh --post-merge` 只跑覆蓋測試與相關測試即先落地，全套 `make verify` 由背景 `trunk_verify.sh` 非同步驗證並推進 `verified` ref。
- **水藍／綠色（第三人關票）**：做完與審過的人都不能關票；永遠由第三個 context 確認改動已進 `verified`、檢查審票棒貼的重現指令與紅綠輸出（L1 且不在 `.protocol/tools/lib/review_policy.py` 例外清單的票可由實作棒直送 `needs-close`，關票端先驗 `review_policy.review_required`（票頭與估算（`ticket_level.estimate`）皆須為 L1）並於隔離樹重跑 Resolution 的突變），才由 `close_ticket.sh` 結案。

### 跨機器回報上游與發佈閉環（GitHub Issues）

消費者 repo（從發佈版安裝）發現協定缺陷時，不直接修改 `.protocol/` 快取，而是走 GitHub Issues 雙向閉環：

```mermaid
flowchart LR
    subgraph Consumer["消費者 repo（發佈版機器）"]
        C1["對 agent 說「回報上游GITHUB」<br/>產出含 Slug、## 問題 與 ## 前提查證 草稿"] --> C2["./.protocol/tools/report_upstream.sh<br/>附 hostname 與協定版本 SHA"]
        C3["git pull + auto_reinstall.sh<br/>自動切換至新版快取"]
    end

    subgraph GitHub["GitHub（協定上游 Repo）"]
        GH1["GitHub Issue（開啟）"]
        GH2["GitHub Issue（自動關閉）<br/>+ 新版 release commit"]
    end

    subgraph Upstream["主力開發 repo（協定本體）"]
        U1["import_issues.py --watch<br/>收成本地 needs-triage 票"] --> U2["PUSH 實作 → 審核 → 關票<br/>trunk_verify 綠燈"]
        U2 --> U3["import_issues.py 自動關 Issue<br/>publish_release.sh 切版推送"]
    end

    C2 -- "gh issue create" --> GH1
    GH1 --> U1
    U3 --> GH2
    GH2 -. "下次拉取升級" .-> C3

    style C2 fill:#fde2e4,stroke:#b5179e,color:#1f2328,stroke-width:2px
    style GH1 fill:#fef3c7,stroke:#b45309,color:#1f2328,stroke-width:2px
    style U2 fill:#e0e7ff,stroke:#4338ca,color:#1f2328,stroke-width:2px
    style GH2 fill:#dcfce7,stroke:#15803d,color:#1f2328,stroke-width:2px
```

---

## 2. `Status:` 的狀態機

**票只有這 9 個合法狀態，而 `Stage:` 是 `Status:` 的確定性函數（由 `check_queue.py` 強制比對）。**

```mermaid
stateDiagram-v2
    [*] --> draft: new_issue.sh
    draft --> needs_triage: 內容寫完待裁
    draft --> ready_for_agent: 規格與前提查證已完整
    needs_triage --> ready_for_agent: 裁決端寫 ## Decision
    needs_triage --> ready_for_human: 需要使用者決定
    needs_triage --> needs_info: 等前置票或尚未存在的事實
    needs_triage --> wontfix: 裁決不做
    ready_for_human --> needs_triage: 使用者回覆
    ready_for_human --> ready_for_agent: 使用者直接拍板
    needs_info --> ready_for_agent: 條件成立升格
    ready_for_agent --> needs_review: implement 棒或快車道完成
    ready_for_agent --> needs_close: L1 implement 且不在例外清單
    ready_for_agent --> needs_close: 未開工 Red 票且 trunk 綠、verified 含 culprit
    ready_for_agent --> needs_triage: 實作遇規格落差
    ready_for_agent --> wontfix: 決定不做
    needs_review --> needs_close: 審過通過（含 重現： 行）
    needs_review --> ready_for_agent: 退回重做（Bounces +1，< 2）
    needs_review --> needs_triage: Bounces >= 2 或有未裁落差
    needs_close --> resolved: close_reproduced.py / close_ticket.sh
    needs_close --> needs_triage: 重現失敗或發現未裁事項
    needs_close --> ready_for_agent: 關票前發現實作缺漏（Bounces +1）
    resolved --> [*]
    wontfix --> [*]

    note right of draft
        draft / needs-info / ready-for-human
        不由收件匣叫醒（NEVER_WAKES）
        needs-info 另由 decider_loop 重查
    end note
    note right of needs_close
        關票的是第三個 context
        寫的人、審的人都不行
        共用阻塞凍結關票，票頭仍為 needs-close
    end note
```

**三條治理不變式從這張圖直接成立**：

1. **做完最後一筆改動的人不可以寫 `resolved`。** 一般寫 `needs-review`，L1 且不在例外清單的實作棒可寫 `needs-close`（由關票端驗 `review_policy` 並重跑突變）。
2. **審過通過的人也不能關。** 只能寫 `needs-close`。
3. **`draft`、`needs-info`、`ready-for-human` 不由收件匣叫醒**（`inbox_scan.NEVER_WAKES`）。`needs-info` 另由 `decider_loop.py` 重查；具名前置未全部結案時不啟動模型，契約見 [等待票的具名前置重查](issue-tracker.md#等待票的具名前置重查)。

---

## 3. 一條 PUSH 鏈與背景服務的互動（時序圖）

以下呈現現行自動化流水線（`services.sh start` 啟用時）從派工、實作、獨立審查、合併後驗證到第三人關票的完整時序：

```mermaid
sequenceDiagram
    participant D as push_driver.py<br/>(常駐派工器)
    participant P as push_one.sh<br/>(單棒啟動器)
    participant L1 as implement 棒<br/>(Claude/Codex/Agy)
    participant G as push_stop_gate.sh<br/>(收尾硬閘門)
    participant L2 as review 棒<br/>(跨模型一次性)
    participant Git as git (master / verified)
    participant TV as trunk_verify.sh<br/>(合併後驗證)
    participant DL as decider_loop.py<br/>(自動裁決／關票)

    D->>D: 掃描 ready-for-agent / push<br/>檢查 After:、Touches: 模式、額度
    D->>P: push_one.sh 票 implement --agent <picked>
    P->>P: flock 票×階段 + 檢查契約檔存在
    P->>L1: 透過 agent_runner.py 啟動（獨立 worktree）
    L1->>L1: 改碼 + 覆蓋測試 + mutate.sh 反向突變
    L1->>Git: integrate.sh --post-merge 併回 master<br/>header → needs-review / push / review
    L1->>G: 嘗試結束回合
    G->>Git: 驗證 master 上已 commit 且路由合法
    G-->>L1: 放行
    L1-->>P: exit 0（記錄 legs.tsv 成本與牆鐘）

    par 背景全套驗證
        TV->>Git: 偵測 master 前進，跑 make verify
        TV->>Git: 綠燈 → 推進 verified ref（紅燈則 bisect）
    and 自動接棒審查
        D->>P: push_one.sh 票 review --agent <different>
        P->>L2: 透過 agent_runner.py 啟動（獨立 worktree）
        L2->>L2: 重跑覆蓋測試 + 重跑突變寫 重現：行 + 盲點檢查
        L2->>Git: integrate.sh --post-merge 併回 master<br/>header → needs-close / decider / close
        L2->>G: 嘗試結束回合（驗 close_reproduced.py --check）
        G-->>L2: 放行
    end

    DL->>Git: 偵測 needs-close / decider 且改動已在 verified 內
    DL->>DL: 主樹 preflight → --check 審票紅綠證據（不建隔離樹、不佔車道）
    alt 共用守衛失敗（exit 6）
        DL->>DL: 還原關票檔案、凍結整條關票路徑、通知一次
        opt 無同名未結 Blocker 票
            DL->>Git: 一個 blocker- 回合開修復票（Blocker + Origin）
        end
        D->>P: ready/review 排序 Red → Blocker → 其他
        TV->>Git: 修復落地並驗綠，推進 verified
        DL->>Git: verified 前進才重跑共用守衛
        DL->>DL: 守衛轉綠：解凍、通知一次、恢復被擋票關票
    else 共用守衛通過
        DL->>Git: --close-only：寫 ## 關票 + close_ticket.sh + commit（resolved）
    end
```

**四個關鍵機制**：

- **鏈是由 committed header 驅動的**，不是由那一棒口頭宣稱「我做完了」。半路撞預算或超時而死，就留下 worktree branch 讓下一棒接手或由裁決端處置。
- **`flock` 鎖的是「票 × 階段」**，加上 `Touches:` 重疊檢查與 `After:` 依賴序，不同票可以安全併行，同一票同一階段絕不會出現雙胞胎。
- **合併後驗證解耦速度與全套測試**：單棒只跑覆蓋測試與相關測試即可合併，全套 `make verify` 在背景跑並推進 `verified`；關票閘門（`close_reproduced.py`）會確認改動已進 `verified` 才准結案。
- **跨模型互審**：`agent_pick.py` 依額度與權重在 Claude / Codex / Agy 之間選派，審票棒預設避開實作棒用過的 CLI，降低同模型盲點。

---

## 4. 閘門與守衛一覽（不靠 prompt 自律）

```mermaid
flowchart LR
    subgraph PreTool["PreToolUse 閘門（動手前攔截）"]
        PT1["kill_guard.py<br/>擋下對 protected_paths 的破壞性寫入"]
        PT2["pipeline_guard.py<br/>擋下會吃掉 exit code 的 cmd | tail"]
        PT3["push_suite_guard.sh<br/>擋下 PUSH 棒偷跑全套 make verify"]
    end
    subgraph StopInteractive["常駐 / 互動 session 收尾"]
        S1["回合結束"] --> SG["stop_gate.sh"]
        SG --> SG1["指名給 decider 的票<br/>needs-triage / needs-review / needs-close"]
        SG --> SG2["票改了但沒 commit"]
    end
    subgraph StopPush["PUSH 一次性 session 收尾"]
        S2["回合結束"] --> PG["push_stop_gate.sh"]
        PG --> PG1["沒 commit 或沒路由就想結束"]
        PG --> PG2["非 close 棒想把票結案<br/>（resolved / wontfix / closed）"]
        PG --> PG3["review 交 needs-close 時<br/>close_reproduced.py --check 必須過"]
    end
    subgraph Codex側["Codex Stop 分流"]
        CD["codex_stop_dispatch.sh"] -- "有 CLAUDE_PUSH_TICKET" --> PG
        CD -- "沒有 marker" --> SG
    end
    subgraph Preflight["開票與派工前靜態閘門"]
        PF1["premise_gate.py<br/>檢查 ## 前提查證與 v2 必填章節"]
        PF2["ticket_preflight.py<br/>列相關測試、估 Level、查衝突"]
        PF3["check_queue.py<br/>驗證全部票頭與 QUEUE.md 一致"]
    end
```

| 閘門 | 判準 | 為什麼要分開 |
|---|---|---|
| `stop_gate.sh` | 這個 session 的 `SESSION_ROLE` 是不是 `decider` | 它服務**常駐／互動**的人：把待裁決的票塞到你面前 |
| `push_stop_gate.sh` | 環境變數 `CLAUDE_PUSH_TICKET` 在不在 | 它服務**那一棒**：不准半途而廢、不准越權結案、驗 `重現：` 格式 |
| `codex_stop_dispatch.sh` | 同上那個 marker | Codex 兩種身分都會用，而 hook 只能掛一個 |

**兩個 Stop 閘門不可以合併**，理由是它們的規則互斥：PUSH 棒只負責單張票單階段，不該被其他票的收件匣擋住；而常駐裁決端不該套用 PUSH 棒的單票退出規則。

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
現在的形狀是：**沒有常駐 worker 在等，需要工作的時候才長出一個一次性 session**。

### 5.2 **結論落檔，不回傳**（這一條沒變）

任何要活過這個 turn 的結論，**在得出的那一刻就寫進票檔並 commit**。
判準：**只送回呼叫者 → 用 subagent 或快車道；要送到別人、或要活過呼叫者 → 開票。**

**在 PUSH 底下這條變得更硬**：一棒死掉之後**沒有任何 context 留下來**，
它唯一的遺產就是 commit、票檔段落與 header。

### 5.3 **關票的永遠是第三個人**（這一條沒變，而 PUSH 讓它自然成立）

**已知例外：快車道。**互動 session 當場做完的票依 skill `work-ticket` 步驟 5 預設自己審、自己關（〈速度優先於棒數〉，使用者 2026-08-30、2026-11-24 裁示）；只有改到 `review_policy.EXCEPTIONS` 的路徑或使用者明說要獨立審才送審票棒。

寫的人、審的人、關的人是**三個不同的 context**——在 PUSH 底下前兩個是兩個一次性 session，
第三個是 `decider_loop.py`（或互動裁決端）。

**而第三步不是蓋章，歷史實測多次抓到前兩棒漏網**：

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
push_one.sh       沒有呼叫者角色限制
push_driver.py    沒有呼叫者角色限制
push_stop_gate.sh 判準是 marker 在不在，**它擋的是那一棒，不是叫起它的人**
close_ticket.sh   **也沒有角色檢查**，它只檢查票的狀態必須先是 needs-close
```

**所以 `decider` 是一個位址，不是一種權限。** 誰都可以打 `push_one.sh`，包括人、常駐 `push_driver.py`、或任一個 Claude / Codex / Agy session。

**閘門是用 `--settings`（Claude）或 `.codex/hooks.json`（Codex）在啟動時注入的，與呼叫者的環境無關。**
`agent_runner.py` 統一封裝 Claude、Codex、Agy 三種 CLI 的呼叫與用量量測。

**常駐裁決由 `decider_loop.py` 承接時**：互動 session 預設自動退成 `implementer` 角色（討論與開票用，不與 `decider_loop` 搶同一張 `needs-close` 票）；需要手動指定時用 `SESSION_ROLE=implementer|decider`。

---

## 7. 沒有人在的時候誰推進與撿擱淺的票

一棒可能死在「已經 commit、還沒路由」之間（撞到預算或牆鐘上限），或需要無人值守持續推進：

```
services.sh start            一次啟動本 repo 的背景服務（push_driver / trunk_verify / decider_loop / board / remote_chat）
push_driver.py --watch       持續撿起 Owner: push、條件滿足的票（含擱淺未路由的票，最多重試至 Hits 上限）
decider_loop.py --watch      自動檢查審票證據關票（close_reproduced.py）或跑一次性 decider_turn.sh 處理待裁決事件
SessionStart                 只印簡報，不自動花錢起棒（刻意的：開場看一眼不該消耗額度）
```

**核心協定本身仍不依賴任何常駐服務**：停掉 `services.sh` 之後，單靠 `push_one.sh`、`integrate.sh`、`close_reproduced.py` 與 hook 仍可完全手動運作。

---

## 8. 傳輸層：兩個 POSIX 原語，零個外部框架

```
git      票的傳輸、併行隔離（worktree）與完整歷史。「誰在什麼時候改了哪一行」是免費的
flock    票×階段去重、票號配發、整合佇列與驗證鎖的原子性
```

**沒有 broker、沒有資料庫、沒有 message bus。**
所有狀態檔都在 git 裡（票、`QUEUE.md`、`verified` ref），背景服務只是薄薄的 Python / Bash 迴圈，隨時可 `services.sh stop` 停掉重開，不遺失狀態。

**這個選擇有一個常被低估的後果**：**協定的全部決策與演進都可以用 `git log` 稽核**。
「那件事當初是怎麼決定的」永遠有原文答案。

---

## 9. 成本：多模型不同單位，不可混加

```
Claude 的一棒    有金額上限（--max-budget-usd，預設 6.00），記錄精確美元成本與 token
Codex 的一棒     沒有單棒美元上限，界線是牆鐘（timeout 預設 1800 秒）與 5h／週額度（codex_quota.py）
Agy 的一棒       界線是牆鐘（timeout 預設 1800 秒；停滯偵測看 --log-file），由 agent_runner.py 統一量測牆鐘與用量，依設定模型派工
```

**跨 CLI 唯一可直接橫向比較的是牆鐘（wall seconds）**；不同 CLI 的金額與 token 口徑不混加。
所有執行紀錄（PUSH 棒、`decider_turn`、快車道）統一寫入 `legs.tsv`，由 `./.protocol/tools/board.py` 與 `./.protocol/tools/cost_report.py` 分段統計。

---

## 10. 它對 harness 的唯一硬需求

> **session 嘗試結束回合時要能執行一個閘門，而那個閘門必須能「要求 session 繼續」，
> 不能只能「通知」。**

**這是唯一一條 MUST**，確保沒有 commit 或沒有路由的 session 無法靜默離場。

其餘全部可以降級：`SessionStart` brief 沒有的話冷啟動讀 `QUEUE.md`；
常駐服務不開的話退回手動 `push_one.sh`；Telegram 沒有的話只剩終端與網頁看板。

---

## 11. P4 之後量到的（與 2026-08-12 凍結的基準並列）

```
                      基準（PULL）        PUSH 轉換後基準（2026-08-15）
make verify WALL      195.20 s            **89 s**          −54%
後端測試              2695 / 177.09s      2675 / 74.51s     每條成本 2.4 倍改善
roster.py             1080 行             405 行
stop_gate.sh          391 行              245 行
常駐 session 需求      4 個（1+3）         **0 個**（改為按需一次性棒＋可選背景腳本）
合法的 Owner:         decider + 3 個槽     **decider · push**
```

**測試數幾乎沒變（−20），而牆鐘減半**——降的不是「測試變少」，是那些每條都 spawn 子行程並等寫死超時的 PULL 時代測試被刪掉了。後續 2026-10 引入合併後驗證（`integrate.sh --post-merge` + `trunk_verify.sh`）再進一步把單棒等待全套測試的牆鐘從關鍵路徑移到背景。

---

## 12. 它不擅長什麼

**① 大規模平行輸給確定性 fan-out。** 要同時展開幾十個無狀態子任務做大量掃描，適合用工作流腳本而非開幾十張票。

**② 裁決仍然是瓶頸，而且是設計上的。** 所有規格落差都路由到 `decider` 位址。
**加執行者不會自動解決規格模糊**——需要把票寫清楚。

**③ 維護這套工具本身會吃成本，而它是可指名的。** 所以協定裡有一條節制規則：
**開票之前先問「這是不是某個已知不變式的推論」**——是的話去補那條不變式的守衛，不要修第 N 個症狀。

**④ 一棒的品質取決於它讀到什麼。** 它沒有你的對話 context，只有票、`CLAUDE.md` 與 repo。
**票寫得含糊，那一棒就會照含糊的做**——而它不會回頭問你，它會做完然後死掉。

---

## 13. 想深入的話

| 想知道 | 去哪 |
|---|---|
| 怎麼操作（路由、審票、指派） | [`.protocol/docs/agents/cross-session-decisions.md`](cross-session-decisions.md) |
| 合併後驗證與整合程序 | [`.protocol/docs/agents/integration.md`](integration.md) |
| 裁決端這個角色怎麼運作 | [`.protocol/docs/agents/decider-role.md`](decider-role.md) |
| 票檔格式、狀態值與白話術語對照 | [`.protocol/docs/agents/issue-tracker.md`](issue-tracker.md)、[`triage-labels.md`](triage-labels.md)、[`vocabulary.md`](vocabulary.md) |
| 所有工具與指令索引 | [`.protocol/docs/agents/tools.md`](tools.md) |
| 消費者 repo 設定項（`.protocol.json`） | [`.protocol/docs/agents/protocol-config.md`](protocol-config.md) |
| **P4 之前是什麼樣子、為什麼要換** | `docs/agents/legacy/2026-08-11-ARCHITECTURE-pull-era.md`（**只在協定原始碼 repo 裡，不隨協定投放**——`issues/109`） |
