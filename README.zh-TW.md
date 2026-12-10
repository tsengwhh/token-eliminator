# session-workflow
[English](README.md) | 繁體中文

**前言**

本來只是因為預算不高，有多個20美元方案的Agent工具想輪流分攤用量，一開始只是土炮 Multi-Agent，後來做著做著變成 Workflow，近期看了一些演算法推薦的影片和文章時，回過神發現自已手上的東西已經有一點點像小型的Factory了。雖然本質上還是 Vibe coding toy。

**以 Git 為狀態機的多 AI Agent 軟體工程協作協定。**

讓多個 AI coding session（**Claude Code、Codex、Agy**）在同一個 repo 裡平行分工、獨立互審、自動驗證——不互相覆蓋、不靠口頭承諾、結論不隨對話壓縮消失，而且每一步都能在 `git log` 裡完整稽核。

> **關於這個發佈 repo**：這裡只放通過完整測試的工具本體，不含開發歷史與內部票。

---

## 核心特色

- **Git 即狀態機，票即單一真相**：每張工作票就是 `.scratch/<feature>/issues/NN-<slug>.md`，前 3 行（`Status:` / `Owner:` / `Stage:`）驅動整條流水線。零資料庫、零外部 broker、零訊息佇列。
- **無狀態一次性 PUSH 棒＋多模型混跑**：每個階段在獨立 `git worktree` 啟動全新 session，做完即 commit 交棒並退出。依各家額度與權重動態在 **Claude / Codex / Agy** 間派工，且審票棒預設跨模型互審。
- **三權分立＋反向突變驗收（`mutate.sh`）**：實作、審查、關票永遠是**三個獨立的 context**。驗收不只看測試綠燈，必須把缺陷塞回程式碼確認測試真的變紅（殺掉突變），審票棒獨立重現並貼紅綠輸出，關票端透過 `close_reproduced.py` 檢查證據後放行（不重跑突變）；L1 且不在例外清單的票實作後可直送 `needs-close`，由關票端驗 `review_policy` 並於隔離樹重跑 Resolution 的突變。
- **合併後驗證（Post-Merge Verification）＋自動 Bisect**：單棒只需通過覆蓋測試與相關測試即可經 `integrate.sh --post-merge` 快速落地；背景 `trunk_verify.sh --watch` 非同步跑全套 `make verify`，綠燈推進 `verified`，紅燈自動 `git bisect` 抓出 culprit。
  整合遇 `exit 11` 時會保留現場並列出衝突檔與 master commit 摘要；棒內自解與止損依 [整合規範](docs/agents/integration.md)〈`exit 11` 衝突自解與止損〉。
- **多層機械硬閘門（Hooks）**：不靠 prompt 文字自律。透過 `Stop` / `PreToolUse` hook 與靜態檢查強制擋下「未 commit 就離開」、「越權自行結案」、「管線吃掉 exit code」、「誤刪受保護檔案」與「缺前提查證的票」。
- **核心零常駐、服務隨開隨停**：只靠檔案、Git 與 hook 就能手動運作；需要無人值守流水線時，一行 `./.protocol/tools/services.sh start` 即可啟用自動派工、自動關票裁決、合併後驗證、即時看板與 Telegram 遠端控制。
- **跨機器回報上游與自動發佈閉環（GitHub Issues）**：在別台機器的消費者 repo 遇到協定問題時，只要對 agent 說「**回報上游GITHUB**」，即可透過 `report_upstream.sh` 帶上版本資訊開成上游 GitHub issue；主力開發端 `import_issues.py` 收票修復結案後自動關 issue 並切版發佈，消費者 `git pull` 即自動升級。

---

## 運作方式

自動派工的 `Touches:` 重疊模式預設為 `soft`，可設為 `strict`；候選選擇上限與啟動器限制見 [設定表](docs/agents/protocol-config.md) 的 `touches_mode`。

等待具名票結案的 `needs-info` 票可在 header 填 `Recheck-After:`；拆票母票列齊全部等待子票，
前置全部 `resolved` 後才啟動模型核對恢復證據。欄位格式、阻擋條件與 `After:` 的差異見
[等待票的具名前置重查](docs/agents/issue-tracker.md#等待票的具名前置重查)。

### 1. 一張票的完整生命週期

```mermaid
flowchart TD
    A["開票<br/>./.protocol/tools/new_issue.sh"] --> B{"規格已定案？"}
    B -- "待裁決" --> C["needs-triage / decider<br/>寫 ## Decision"]
    B -- "已完整" --> D["ready-for-agent / push / implement"]
    C -- "需要人決定" --> H["ready-for-human / parked"]
    C -- "裁決完成" --> D

    D -- "標準 PUSH 鏈<br/>push_driver.py 自動選模型派棒" --> E["一次性 implement 棒<br/>worktree 實作 + mutate.sh 突變<br/>integrate.sh --post-merge 併回 master"]
    D -- "快車道（互動當場做完）<br/>subagent_brief.sh" --> FT["build-to-spec subagent<br/>worktree 實作 + 呼叫者整合"]

    E -- "遇規格落差（只列不裁）" --> C
    E -- "L2+ 或例外清單" --> G["needs-review / push / review"]
    E -- "L1 且不在例外清單" --> I
    FT --> G

    G -- "跨模型獨立第二雙眼睛" --> R["一次性 review 棒<br/>重跑覆蓋測試 + 重現突變寫 重現：行"]
    R -- "退回（Bounces +1，< 2）" --> D
    R -- "Bounces >= 2 或有未裁落差" --> C
    R -- "審過通過" --> I["needs-close / decider / close"]

    E -. "背景非同步全套驗證" .-> TV["trunk_verify.sh --watch<br/>綠燈推進 verified / 紅燈 bisect culprit"]
    TV -. "改動已進 verified" .-> K

    I --> K["第三個 context：decider_loop / 裁決端<br/>close_reproduced.py 檢查證據（L1 重跑突變）"]
    K -- "證據齊備且已驗證" --> L["close_ticket.sh<br/>resolved / closed"]
    K -- "證據缺項或發現落差" --> C

    style E fill:#fde2e4,stroke:#b5179e,color:#1f2328,stroke-width:2px
    style R fill:#e0e7ff,stroke:#4338ca,color:#1f2328,stroke-width:2px
    style TV fill:#fef3c7,stroke:#b45309,color:#1f2328,stroke-width:2px
    style K fill:#dbeafe,stroke:#1d4ed8,color:#1f2328,stroke-width:2px
    style L fill:#dcfce7,stroke:#15803d,color:#1f2328,stroke-width:2px
```

### 2. 系統架構與背景服務分工

```mermaid
flowchart LR
    subgraph Git["唯一真相層（Git Repo）"]
        T[".scratch/ 票檔與 QUEUE.md<br/>Status / Owner / Stage"]
        WT["獨立 git worktree<br/>每棒隔離不互蓋"]
        VR["master 與 verified ref"]
    end

    subgraph Agents["一次性執行層（PUSH 棒）"]
        AR["push_one.sh + agent_runner.py<br/>Claude / Codex / Agy"]
        HK["硬閘門 Hooks<br/>push_stop_gate / kill_guard / pipeline_guard"]
        AR --- HK
    end

    subgraph Services["可選背景服務（services.sh start）"]
        PD["push_driver.py<br/>依額度、依賴與 Touches 模式自動派工"]
        TV["trunk_verify.sh<br/>合併後全套驗證與 bisect"]
        DL["decider_loop.py<br/>檢查審票證據自動關票與裁決"]
        BD["board.py / Web 看板<br/>狀態、成本與在飛進度"]
        TG["remote_chat.py<br/>Telegram 遠端對話與落地"]
    end

    PD -- "派棒" --> AR
    AR -- "integrate.sh --post-merge" --> WT
    WT --> VR
    TV -- "推進 verified" --> VR
    DL -- "close_reproduced.py" --> T
    T --> PD
    T --> DL
    T --> BD
    TG -- "land.sh" --> T
```

### 3. 規則與角色分層

PUSH、裁決與遠端對話啟動器都先要求讀對應的角色契約，再由契約引用程序 skill。
角色契約隨協定掛載提供；消費者更新協定即可取得。

```mermaid
flowchart TD
    G["全域規則書<br/>共同不變式"] --> R["流程角色契約<br/>權限、依賴與路由出口"]
    R -- "依情境載入" --> S["程序 Skills<br/>執行與驗收步驟"]
    R -. "依權限與需要委派" .-> C["能力型 Subagents<br/>實作、探索或機械作業"]

    style R fill:#e0e7ff,stroke:#4338ca,color:#1f2328,stroke-width:2px
    style S fill:#dcfce7,stroke:#15803d,color:#1f2328,stroke-width:2px
```

六個流程角色為 `implement`、`review`、`close`、`triage`、`decider`、`remote`。
角色與能力型 subagent 的對照見 [術語說明](docs/agents/vocabulary.md#角色相關四個概念不要混用)，
完整分層與啟動入口見 [架構說明](docs/agents/architecture.md#規則角色契約程序與能力分層)。

### 4. 跨機器回報上游與發佈閉環（GitHub Issues）

```mermaid
flowchart LR
    subgraph Consumer["消費者 repo（發佈版機器）"]
        C1["對 agent 說「回報上游GITHUB」<br/>寫含 Slug 與 ## 前提查證 草稿"] --> C2["./.protocol/tools/report_upstream.sh<br/>附 hostname 與協定版本 SHA"]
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

## 給 AI Session 的直接指引（讀完即可動手）

> **給使用者**：把本 repo clone 到本機（例如 `~/session-workflow`）後，直接在你的專案開一個 AI session，貼上這一句即可：
> ```text
> 請讀 ~/session-workflow/README.md 的「給 AI Session 的直接指引」，幫我把 session-workflow 安裝並設定到目前這個 repo。
> ```

**如果你是讀到這份 README 的 AI Coding Session，請直接依以下步驟行動：**

1. **先判斷目前任務**：
   - **初次安裝到目標 repo（`<TARGET_REPO>`）** → 走步驟 2–5。
   - **已安裝、要更新協定** → 在本發佈 repo 執行 `git pull`，回到 `<TARGET_REPO>` 執行 `./.protocol/tools/needs_reinstall.sh`（回傳 `1` 時照它印出的指令執行安裝）。
   - **已安裝、要開始日常開發** → 讀 `<TARGET_REPO>` 的 `CLAUDE.md`、`.scratch/QUEUE.md`，並執行 `./.protocol/tools/board.py` 確認未結票與驗證狀態；工具索引見 `.protocol/docs/agents/tools.md`。
   - **目標 repo 是舊版複製模式** → 改照本發佈 repo 的 [docs/agents/core-migration-prompt.md](docs/agents/core-migration-prompt.md) 執行遷移。
2. **安裝前檢查**：確認環境為 Linux／WSL2，且具備 `python3`（≥ 3.9）、`git`、`flock`、`timeout`、`rsync`；確認本發佈 repo 與 `<TARGET_REPO>` 的 `git status` 狀態（不可修改本發佈 repo）。
3. **先預覽再安裝**：在本發佈 repo 根目錄執行 `./install.sh <TARGET_REPO> --dry-run`，將預計異動的檔案與提醒回報給使用者；取得同意後再執行 `./install.sh <TARGET_REPO>`。
4. **引導完成專案設定（不替使用者猜測）**：
   - 依 `install.sh` 印出的兩段內容，請使用者確認後補進 `<TARGET_REPO>/CLAUDE.md`；`~/.claude/CLAUDE.md` 屬使用者層級設定，**務必先取得明確同意**再寫入。
   - 檢查 `<TARGET_REPO>/.protocol.json`：向使用者確認需要防誤刪的 `protected_paths`（例如正式資料庫）與派工權重等設定（完整鍵見 `.protocol/docs/agents/protocol-config.md`）。啟動服務前，核對安裝輸出的三角色有效來源、候選與停用欄位；缺省可能使用 Claude，如需保留額度，依 [角色候選與權重](docs/agents/protocol-config.md#啟動前確認角色候選與權重) 明設各角色政策。
   - 檢查 `<TARGET_REPO>/Makefile` 是否已有 `verify` 目標；若沒有，詢問使用者完整測試指令並協助補上。
5. **驗收與收尾**：
   - 在 `<TARGET_REPO>` 執行以下三個指令，確認全部回傳 `0`：
     ```bash
     ./.protocol/tools/board.py && python3 .protocol/tools/check_queue.py && ./.protocol/tools/roster.py
     ```
   - 列出新增／修改的設定檔，請使用者確認後以明確路徑 `git add` 並 commit。
   - **不要擅自啟動背景服務**：完成後詢問使用者是否要執行 `./.protocol/tools/services.sh start`。
6. **硬邊界（不可違反）**：
   - 絕不直接修改 `.protocol/` 指向的版本快取；絕不對這個唯讀發佈 repo 執行 `git push`；絕不 commit `.env.notify`。
   - 之後若在消費者 repo 遇到協定問題且使用者說「**回報上游GITHUB**」，照 `.protocol/docs/agents/skills/open-ticket/SKILL.md` 的回報上游分支寫草稿並執行 `./.protocol/tools/report_upstream.sh <草稿檔>`。

---

## 系統需求

- **Linux 或 WSL2**。工具會讀 `/proc`，並使用 `flock`、`setsid`，目前不支援 macOS 與原生 Windows。
- `python3`（3.9 以上）、`git`、`flock`、`timeout`、`rsync`。
  Debian／Ubuntu 可直接安裝：
  ```bash
  apt install util-linux coreutils rsync python3
  ```
- **Claude Code** 需先登入；若要派工給 **Codex** 或 **Agy**，各自的 CLI 也需先登入。
- **回報上游（選用）**：若要從消費者 repo 使用「回報上游GITHUB」功能，需安裝並登入 `gh` CLI（使用 fine-grained PAT 時需具備 `Issues: Read and write` 與 `Contents: Read-only` 權限）。

---

## 下載

clone 到本機，例如 `~/session-workflow`：

```bash
git clone https://github.com/tsengwhh/token-eliminator.git ~/session-workflow
```

clone 下來的這個資料夾就是「協定 repo」。之後每個裝了工具的專案都會記住它的路徑，所以**放好之後就別再搬**（若真的要搬，參考 [`docs/agents/install.md`](docs/agents/install.md) §2）。

---

## 安裝到你的 repo

```bash
cd ~/session-workflow
./install.sh /path/to/your-repo --dry-run   # 先預覽會動到哪些檔案，不會寫入
./install.sh /path/to/your-repo             # 正式安裝；之後更新也是同一行
```

安裝會建立本機版本快取，並讓目標 repo 的 `.protocol` symlink 指向它，**不會把協定工具複製進你的專案**。
若上游有未提交修改會拒絕安裝；消費者端若曾自行改過舊版投放檔，會保留並回報讓你逐項處理。

裝完後，在目標 repo 完成以下 5 步：

1. **貼兩段指引到 `CLAUDE.md`**（`install.sh` 跑完會直接印出內容）：
   - 一段貼到使用者層級的 `~/.claude/CLAUDE.md`，讓這台電腦上其他尚未安裝的 repo 也找得到協定（每台機器一次即可）。
   - 一段貼到該 repo 根目錄的 `CLAUDE.md`。
2. **填寫 `.protocol.json`**：安裝器會產生骨架；若有不能被誤刪的檔案（例如正式資料庫），填入 `protected_paths`。完整設定見 [`docs/agents/protocol-config.md`](docs/agents/protocol-config.md)。
3. **準備 `make verify`**：這是協定唯一要求你的 repo 提供的驗證入口（內容由你決定，通常為跑完整測試套件）。
4. **確認 `.scratch/QUEUE.md` 存在**：安裝器會補齊缺少的 `QUEUE.md` 與 archive，既有內容原樣保留。
5. **檢查並 commit 安裝產生的設定檔**，執行以下三個指令確認皆回傳 `0`：
   ```bash
   ./.protocol/tools/board.py && python3 .protocol/tools/check_queue.py && ./.protocol/tools/roster.py
   ```

更完整的安裝與設定說明見 [`docs/agents/install.md`](docs/agents/install.md)。
從舊版複製模式升級請照 [遷移程序](docs/agents/install.md#從複製模式遷移到-core-掛載)，或直接把 [通用遷移提示詞](docs/agents/core-migration-prompt.md) 交給下游 session。

---

## 更新

```bash
cd ~/session-workflow && git pull
```

拉完之後，已安裝的 repo 下次開啟 session 時，`auto_reinstall.sh` 會在確認安全後自動切換到最新版。
想手動檢查版本狀態，在目標 repo 執行 `./.protocol/tools/needs_reinstall.sh`（`exit 0` 表示最新，`exit 1` 表示可更新並印出指令）。

---

## 日常指令

在已安裝協定的 repo 裡：

```bash
./.protocol/tools/board.py                                                 # 即時看板：未結票、在飛 PUSH、trunk 驗證與成本
./.protocol/tools/services.sh start|stop|status                            # 啟停背景服務（派工、驗證、看板、裁決、Telegram）
./.protocol/tools/new_issue.sh <feature> <slug>                            # 原子配號並建立新票
./.protocol/tools/push_one.sh <票> implement|review --agent claude|codex|agy   # 手動派出一棒實作或獨立審查
./.protocol/tools/mutate.sh <檔案> <old> <new> -- <測試指令>               # 執行反向突變驗收（不碰 git）
./.protocol/tools/close_reproduced.py <票>                                 # 在主樹檢查審票紅綠證據並關票（無 Review 的 L1 票驗 review_policy 並重跑突變）
./.protocol/tools/close_ticket.sh <票>                                     # 唯一的關票工具（同步更新 QUEUE 與 archive）
./.protocol/tools/cost_report.py --days 7                                  # 近期各模型與票類成本報表
./.protocol/tools/report_upstream.sh <草稿檔>                              # 把協定問題開成上游 GitHub issue（對 agent 說「回報上游GITHUB」）
```

PUSH 四階段先讀 `.protocol/docs/agents/roles/<stage>.md`，派工與缺契約時的處理見 [dispatch](docs/agents/skills/dispatch/SKILL.md)。PUSH `close` 在 linked worktree 的重現與落地依 [close 角色契約](docs/agents/roles/close.md)；各用法見 [工具索引](docs/agents/tools.md)，關票判準見 [close-ticket](docs/agents/skills/close-ticket/SKILL.md)。

手動首派與自動交棒都按當前階段的角色政策檢查；票頭固定 `Agent:` 不合格時等待。人工 `--agent` 越池例外只限當階段，仍檢查配置、停派與額度。角色權重與恢復方式見 [設定說明](docs/agents/protocol-config.md#啟動前確認角色候選與權重)，首派、備援與交棒操作見 [dispatch](docs/agents/skills/dispatch/SKILL.md#派工參數)。

### 進階文件索引

> 以下連結指向本發佈 repo 內的實體文件；安裝到你的專案後，對應檔案位於 `.protocol/docs/agents/`。

| 想了解 | 文件 |
|---|---|
| 完整架構、狀態機、時序圖與設計理由 | [`docs/agents/architecture.md`](docs/agents/architecture.md) |
| 所有工具與 CLI 參數一覽 | [`docs/agents/tools.md`](docs/agents/tools.md) |
| 合併後驗證與整合順序 | [`docs/agents/integration.md`](docs/agents/integration.md) |
| 裁決端運作方式與搶票／快車道規則 | [`docs/agents/decider-role.md`](docs/agents/decider-role.md) |
| 狀態值與術語白話對照 | [`docs/agents/vocabulary.md`](docs/agents/vocabulary.md) |

---

## 使用須知

- **不要手動修改 `.protocol/` 指向的版本快取**：更新會切換掛載點，多個 repo 也可能共用同一份快取。需客製行為請改 `.protocol.json`；設定做不到的，直接對 agent 說「**回報上游GITHUB**」透過 `report_upstream.sh` 回報給上游。
- **背景服務按 repo 手動啟停**：開發時在該 repo 執行 `./.protocol/tools/services.sh start`，用完記得 `stop`；開機不自動啟動是刻意設計。
- **同一個 repo 一次只能在一台機器開服務**：裁決鎖與派工鎖都在本機；兩台機器同時對同一個 repo 開服務會造成重複裁決與重複派工。
- **AI 額度是帳號共用的**：各 repo 的併發上限各自計算，同時對多個 repo 開啟服務會一起消耗同一份 Claude／Codex／Agy 額度。
- **Telegram 憑證放各 repo 的 `.env.notify`**：範本見 `.env.notify.sample`，已列於 `.gitignore`，**絕對不要 commit**。同一個 bot 只能有一個消費者，多台機器請各自建立 bot。
