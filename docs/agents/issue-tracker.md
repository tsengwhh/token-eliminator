# 票就是檔案

票和規格都是 `.scratch/` 底下的 Markdown 檔。**沒有伺服器、沒有 daemon，也沒有訊息佇列**：
交接靠 git，狀態就寫在檔案的前三行。

**這套協定不依賴任何 forge**（GitHub、GitLab 都不需要），
所以跟 `gh`、`glab` 那類流程無關，有沒有 remote 也不影響運作。

## 慣例

- 一個 feature 一個目錄：`.scratch/<feature-slug>/`
- 規格放在 `.scratch/<feature-slug>/spec.md`
- 一張票一個檔：`.scratch/<feature-slug>/issues/<NN>-<slug>.md`，從 `01` 開始編號。slug 只能用小寫英數字和 `-`，`new_issue.sh` 會擋。
  **永遠不要把票合併成一個 tickets 檔。**
- **狀態記在前兩行**：第 1 行 `Status:`、第 2 行 `Owner:`
  （Stage 由 Status 推導，見 `CLAUDE.md`〈票〉，不必寫；合法值見 [`triage-labels.md`](triage-labels.md)）。
  **寫在其他地方都不算**：工具和冷啟動的 session 都只讀這幾行，**寫在內文裡的狀態，它們看不見。**
- 討論一律往檔案底部追加（append）。

## 共用阻塞票頭

| 欄位 | 用途 |
|---|---|
| `Blocker:` | 關票共用阻塞名稱（目前 `archive-guard`）；同值未結票落地去重，派工排在 Red 之後、一般 Priority 之前。 |

## 拆票：子票標題與母子關聯

子票標題使用 ASCII 數字，禁止圈號（①②③）：

- 一般段：`# <子票主題>（#<母票號> <n>/<N>）`
- 最後的總驗收段：`# <子票主題>（#<母票號> <N>/<N>，總驗收）`

子票票頭可選填 `Parent: 52`，值為單一數字母票號，表示由哪張母票拆出。
`check_queue.py` 對未結子票檢查同 feature 目錄的母票：找不到、或母票已是
`resolved`／`wontfix` 時只印警告，不影響 exit code；讀取時也接受 `Parent: #52`。

拆出子票後，母票固定停放為 `Status: needs-info`、`Owner: decider`。
停放前在母票 `## Decision` 與票尾最後一份恢復條件表定好下列契約；完整才算拆票完成：

| 必填項 | 完成判準 |
|---|---|
| 總驗收子票 | 指名最後總驗收票號，涵蓋全部子票整合後的共同契約 |
| Decision 對照 | 母票每條有效 Decision／驗收各有對應子票、測試與證據位置；總驗收逐項核對，不能只列子票狀態。子票是垂直切片（見 skill open-ticket〈切票〉）時，證據位置可直接引用該子票 Review 的突變紅綠，不重跑 |
| verified 覆蓋 | 列出全部子票程式改動的 feature commits，以 `git merge-base --is-ancestor <commit> verified` 逐筆確認 exit 0，並記錄當時 verified SHA；trunk 無紅 |
| 殘留問題 | 每項具名列出已裁結論或承接票；未裁問題與未完成的母票驗收維持阻擋 |
| 關票證據承接 | 指向 [close-ticket 的母票證據承接](skills/close-ticket/SKILL.md#母票證據承接)，指定總驗收最後 Review 的獨立突變指令與來源；有母票自身產品 diff 時走原審查流程 |

恢復條件表至少有以下兩列，將票號、commit 清單與證據位置填實後保存：

| 等待資料 | 觸發條件／重算 | 恢復動作 |
|---|---|---|
| 全部子票落地與總驗收 | 子票均 resolved，逐項對照完整、程式 commits 已入 verified、無 trunk 紅或未裁殘留，且母票無自身產品 diff | 恢復 `needs-triage / decider / close`；裁決端核對來源、建立母票自身 Review，轉 `needs-close / decider / close`，交 close_reproduced 檢查承接的審票紅綠證據後關票，依上列承接程序執行 |
| 任一前置缺項 | 重讀上列資料仍有缺項 | 保持 `needs-info / decider / parked` 並具名列出缺項及重查條件；新設計分歧轉 `needs-triage / decider / close`，母票自身產品變更照原審查流程 |

查表只恢復路由，不是已重現突變的證據；已裁政策沿用既有 Decision，缺少資料就記缺項，不重新詢問相同政策。

## 等待票的具名前置重查

`needs-info / decider / parked` 的票可在 header（第一個空行之前）填
`Recheck-After: 764, 765`，列出同 feature 內全部必須 `resolved` 的前置票號。
拆票母票應填全部等待子票，並保留完整恢復條件表。值為逗號分隔的十進位數字；
空值、非法值、缺檔、同號多檔、`wontfix` 或任何尚未 `resolved` 的前置都阻擋模型重查，
DECIDER log 會列出原因。內文提到欄位不會啟用此機制。

等待期間由程式判斷，不因無關票結案、`verified` 前進、母票內容更新或 loop 重啟叫模型。
全部前置 `resolved` 後才由模型核對最後恢復條件表的 Review、驗收與 `verified` 證據；
子票結案本身不等於母票驗收通過。此後只有母票全文、具名前置全文或 `verified` 改變才重查，
無關票結案不重查；既有成功去重及失敗重試仍生效。

`After:` 是派工的落地依賴，可接受已有產品落地的部分未結票；`Recheck-After:` 是
等待票重查的全部結案前置，兩者互不替代。未填 `Recheck-After:` 的舊票仍沿用原重查策略。

## 開票用 `.protocol/tools/new_issue.sh`

```bash
./.protocol/tools/new_issue.sh <feature> <slug> [owner]   # 印出它建好的路徑
```

`owner` 只能是 `decider`（預設）或 `push`，**整個地址空間就這兩個**。
這支工具只設定 `Owner:`；**每一張新票都以 `Status: draft` 建立**，並在 stderr 印出接下來該升成什麼狀態。
新票帶 `Template: v2` 與六個 `##` 骨架（含 `## 問題`、`## 冷讀`），v2 的 L2／L3 票冷讀非空才過 `check_queue.py`；升格前依 [open-ticket 的冷讀步驟](skills/open-ticket/SKILL.md#步驟) 派讀並記錄處理結果，L1 可刪除冷讀骨架。

### 章節閘門

`Template: v2` 票升 `ready-for-agent` 時 `check_queue.py` 檢查問題、前提查證、Decision、驗收條件、明確不要做的五個內文章節存在且非空（空＝去掉 `<!-- … -->` 與空白行後無內容）、Decision 末行 `未裁事項：無`、明確不要做的不是單獨「無」（L2／L3 另驗 `## 冷讀` 非空），報 `ready-ticket-spec-incomplete`；舊票只警告、不回補。

### 為什麼要一個路由不到任何人的狀態

票號之所以是原子的，**靠的是檔案已經存在**，所以不能等內文寫完才建檔。
**從建檔到內文寫完的這段時間，票看得見、也路由得到，但讀到它的人什麼都不能做**：
沒有東西可以裁，去改 header 又會跟正在寫的人撞車。

**升格要手動做。** `check_queue.py` 會點名每一張 `draft`，並持續要求它在 QUEUE 裡有一列，
所以忘了升格的代價是「沒有人被叫醒」，而不是「沒有人找得到」。

### `Priority:` 不是排名，而名字是它唯一的問題

這個欄位開頭寫等級，其後最多一句短語（約 15 字內）；完整的「為什麼值得做」寫在票的 `## 問題`（舊票不回補）。`push_driver.py` 的完整排序見 [dispatch](skills/dispatch/SKILL.md#push-棒push_onesh)（`Red:`／`Blocker:` 分組優先於 Priority），
看板依它排序，`check_queue.py` 對認不出的開頭發警告；其餘文字沒有任何程式讀。

**這個欄位不會改名**：改名得動到每一張票，只為了澄清一個一句話就講得清楚的誤會。

### `Touches:` 是可選欄位，`push_one.sh` 用它擋住會撞檔案的並行

票頭（第 4 行起，到第一個空行之前）可以寫 `Touches: app/a.py, tests/`，值是逗號分隔的路徑或 glob（`fnmatch` 語意）。
派新棒（不是續棒）時，`push_one.sh` 會拿它跟**其他**正有棒在跑的票的 `Touches:` 比對。
兩條相等、互相 `fnmatch`、或其中一條是另一條的目錄前綴，就算重疊，以**退出碼 6** 結束；要硬派就明確加上 `--override-touches`。
**兩邊都有宣告才會比對**：沒寫的票不擋別人，也不會被擋；續棒不擋；`check_queue.py` 不檢查這個欄位。
其他退出碼與拒派後的交回程序見 [dispatch skill](skills/dispatch/SKILL.md)。

### `Mutation: none` 是可選欄位，授權無反向突變的票

純文件或實機演練等驗收明定無反向突變的票，由裁決端開票時在票頭寫 `Mutation: none`（不分大小寫）。
最後一個 `## Review（…）` 段改寫唯一一行 `重現：不適用 — <非空理由>`（不可與其他 `重現：` 行並存）時，`close_reproduced.py` 與 `.protocol/tools/hooks/push_stop_gate.sh` 放行且關票不跑突變；不適用於無 Review 的 `## Resolution`（L1 直送）。
只有裁決端可寫此欄位：implement／review 棒自行新增 `Mutation: none` 會被 `.protocol/tools/hooks/push_stop_gate.sh` 擋下。

### `Model:` 是可選欄位，只決定 implement 那一棒的模型

票頭寫了 `Model: claude-haiku-5-5` 時，**只有 implement 棒**會用它；review、close 照各自的預設（opus；review 可由 `.protocol.json` 的 `claude_review_model` 覆寫，見 [protocol-config.md](protocol-config.md)）。
這個欄位在 `claude` 棒**只接受 `claude-` 開頭的完整名稱，給別名一律 die**，因為別名會隨 CLI 版本漂移（`session-workflow/issues/238`）；在 `agy` 棒也接受 agy 支援的模型名（`gemini-*`、`gpt-oss-*`、`claude-opus-5-5-*`、`claude-sonnet-5-5-*`）。
命令列的 `--model` 仍然優先，而且它會同時套用到所有階段、一路帶進鏈裡。
**想讓某個模型試做實作、又要保留獨立審核，就用這個欄位，不要用 `--model`**（`session-workflow/issues/236`）。
命令列的 `--model` 仍然接受別名，因為那是當場打字、當場就看得到結果。
`legs.tsv` 的 `finished` 列有 `model_actual=`，取自該棒 JSON 的 `modelUsage` 鍵（codex 棒為空）。
要求的值跟實際的值對不上，或要求的是別名時，棒結束會在 stderr 印出 `[push] 要求 model=…，實際跑的是 …`。

**claude 棒強度**：implement／review 棒依有效模型族自動帶 `--effort`（優先順序：`--effort` → `.protocol.json` 的 `claude_effort` → 內建預設 `opus=medium`、`sonnet=low`、`haiku=low`；合法值 `low|medium|high|xhigh|max`；未知模型族如 `fable` 及非 implement／review 階段不帶；只有 CLI 明給的 `--effort` 會帶進續棒，見 [protocol-config.md](protocol-config.md)）。

**codex 棒**（`session-workflow/issues/260`）：`--agent codex --model <codex 的模型名>` 會轉成 `codex exec -m`，
`--effort low|medium|high|xhigh` 會轉成 `-c model_reasoning_effort=…`；給 codex 傳 claude 的模型名會 die。
實作棒未明給 `--effort` 時，若 `.protocol.json` 設了 `codex_implement_effort`（字串或按 `Level:` 分派的物件，見 [protocol-config.md](protocol-config.md)）則照該設定；**兩者都沒指定就不帶旗標，交給 `~/.codex/config.toml` 決定。** `legs.tsv` 的 `model=` 只記錄明確給的 `--model`，
沒給就留空（不會去解析 config 回填）。票頭的 `Model:` 不適用於 codex（codex 仍以 `--model` 或 `~/.codex/config.toml` 指定）。

**agy 棒**：支援 `--agent agy` 與 `--model <agy 模型名>`；實作棒未明給 `--model` 與票頭 `Model:` 時，可由 `.protocol.json` 的 `agy_implement_model`（字串或按 `Level:` 分派的物件）覆寫預設模型。未指定票頭 `Model:` 時，driver 在 agy 的 Gemini 池不足且第三方池達門檻時會自動套用 `.protocol.json` 的 `agy_fallback_model`（僅 implement 棒與救援，review 與裁決端不啟用；見 [protocol-config.md](protocol-config.md) 與 [dispatch skill](skills/dispatch/SKILL.md)）。手派要指定第三方池模型時，明給 `--agent agy --model <模型名>`。

### 為什麼這麼小的事需要一支工具

票號以前的做法是「`ls` 出目前最大的號碼再加一」，結果**四個並行 session 一天撞號五次**。
**撞號本身會被大聲報出來**（`check_queue.py` 會報重號），**修復卻是無聲的**：
重新編號之後，其他票裡的交叉引用會指到別張票，
**而引用錯號的 `## Decision`，讀起來跟引用正確的一模一樣。**
這支工具省掉的是這個成本，不是重號本身。

**有三種 race，三種都要處理：**

| race | 處理 |
|---|---|
| 同一棵樹、同一刻 | `flock`：掃描和建檔在同一個臨界區裡（`flock` 的檢查與取得是同一個 syscall） |
| 不同樹、已經 commit | 連 `git log --all` 一起掃（worktree 共用 `.git/objects` 與 refs） |
| 不同樹、都還沒 commit | 鎖的鍵是 `git rev-parse --git-common-dir` ＋ feature，**所以每棵樹拿的是同一把鎖**；掃描時也會列舉 `git worktree list` |

**最後一種要兩半同時成立**：實測過只共用鎖、不做列舉的版本，
兩棵樹完美地依序執行，**結果兩邊都拿到 02/03/04。**

號碼會跳號，**這是對的**：要的是唯一而且遞增，不是連續。

**有一個空窗是刻意留著的**：另一棵樹已經建檔、但還沒 commit 的票。
`check_queue.py` 會對這種情況發出警告，其餘的由它的重號檢查接住。
**三層會大聲報錯的檢查，勝過再加第四個機制。**

**這支工具不是強制的，而且是刻意的。** 手寫票檔仍然有效。這本來就擋不住
（agent 直接 `Write` 一個檔案就成了），**假裝擋得住，只會讓下一個人相信一個不存在的保證**。
真正的安全網是 `check_queue.py` 的重號檢查；這支工具只是移除了造成過每一次撞號的那個 race。

### `Level:` 新票必填，`Risk:` 選填

票頭可以寫 `Level: L0..L4`（任務等級）和 `Risk: R0..R3`（風險），定義如下。

| Level | 工作類型 |
|---|---|
| `L0` | 閱讀、蒐集、分類、說明；唯讀，不改程式 |
| `L1` | 小範圍、需求明確、容易驗證（單一函式、小 Bug、單元測試、照既定規格寫的小工具） |
| `L2` | 單一模組的實作與局部重構（跨檔案修改有限）；跨檔或含邏輯／狀態變更 |
| `L3` | 多模組、非同步或複雜的狀態管理（跨模組重構、併發控制） |
| `L4` | 系統架構與高影響的變更；**應拆解，不得以 `ready-for-agent` 直接派工**，只做規劃、拆解、審查，不自動合併 |

| Risk | 工作類型 |
|---|---|
| `R0` | 純讀取、沒有副作用（整理文件、閱讀程式） |
| `R1` | 小型、可逆的局部修改（測試、工具腳本） |
| `R2` | 可能影響使用者流程或多個模組（API 契約、背景任務） |
| `R3` | 有資料遺失、安全或服務中斷的風險；一律要人類核准，不自動合併 |

`Level` 描述的是複雜度和可以自主修改的範圍，**不等於風險**：一個 20 行的改動可以是 `L1`，同時是 `R3`。
`.protocol/tools/lib/ticket_level.py` 依 `Touches:`、驗收條數、突變數**唯讀估算**等級（`ticket_preflight.py`、`check_queue.py` 印警告，不阻擋派工；無 Review 的 L1 直送關票另由 `close_reproduced.py` 驗票頭與估算皆須為 L1；`issues/682`，門檻與 `.protocol.json` 的 `level_modules`／`level_thresholds` 見 [protocol-config.md](protocol-config.md)）。派工與計分卡仍以人工 `Level:` 為準。
`Level:` 新票必填（`ready-for-agent` 時 `check_queue.py` 擋 `L0`–`L3` 以外的值，`L4` 不得 `ready-for-agent`）；`Risk:` 選填；舊票不補，沒寫 `Level:` 的舊票在計分卡歸到 `L?`。
等級估算只計首個 `## 驗收條件` 區段（到下一個同級標題），起始為驗收模式。
只有獨立行 `反向突變：`／`反向突變:`／`突變：`／`突變:`，或
`### 反向突變`／`### 突變` 才切到突變模式；標籤忽略外側空白，普通敘述不切換。
`### 驗收條件`／`### 驗收條件（續）` 或字母條目（`a.`、`- b.`）回到驗收模式並計 A；
數字條目依目前模式計 A 或 M。突變列表使用數字條目；突變模式的表格資料列計 M，表頭與分隔列不計。
fenced code block 與巢狀子項不計條數，也不改模式；後續 Resolution／Review 不納入計算。

`Level: L0`／`L1` 另外還會決定 claude implement 棒的預設模型（`issues/290`）；`claude_implement_model`、`claude_review_model`、`agy_implement_model`、`codex_implement_effort` 設成按 `Level:` 分派的物件時，`Level:` 也決定對應棒的模型或強度（見 [protocol-config.md](protocol-config.md)）；`Risk:` 目前沒有任何工具會讀。
`agent_scorecard.py` 是唯讀的：依 `(agent, model, Level)` 分組，印出票數、一次過、一次做對（無 bounce、審核 pass、無 `規格缺口：` 標記且未弄紅 trunk）、弄紅 trunk、越界、成本與牆鐘的中位數，另於表尾附「規格缺口（按章節）」統計各章節出現缺口的票數；
不到 5 張的組會標「（樣本不足）」（`issues/287`）。
