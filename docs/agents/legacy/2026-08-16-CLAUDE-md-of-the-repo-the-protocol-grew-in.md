# `CLAUDE.md` as it stood in the repo the protocol grew in （2026-08-16 封存）

**這是逐字拷貝，不是摘要。** 保留的理由是：那一份 83,079 bytes 裡有幾十次**可指名的事故與量測**
（日期、commit、實際輸出），而它們大多**只存在於那一份散文裡**——
`docs/agents/cross-session-decisions.md` 有重疊但不是超集。

**它為什麼被換掉**：2026-08-16 協定拆成自己的 repo 之後，
`~/20260223-FTP-trainning` 變成一個**只有訓練產品**的消費者，
而它的 `CLAUDE.md` 有 66KB 是協定規則——**那些每個請求都要付一次錢**
（`session-workflow/issues/97` 量到約 20–27k token／請求）。
那一份被改寫成「產品規則 + 一節最小協定整合」，約 20KB。

**這一份是那次改寫的還原點。** 要找「某條規則當初是為了什麼事故寫的」就讀這裡，
不要憑印象重建它。改寫後的版本在 `~/20260223-FTP-trainning/CLAUDE.md`，
協定自己的版本在本 repo 根目錄的 `CLAUDE.md`。

---

# Repository Guidelines

## Session 開場：照 SessionStart hook 印的做

**開場步驟不寫在這裡。** `tools/session_start_brief.sh` 掛在 `SessionStart` hook 上，
每次啟動與壓縮之後都會印出**當下算出來的**角色、槽位、有沒有票在等你、以及要跑的指令。

**這一節 2026-08-08 從三行指令縮成這樣**：原本那三行（`--me`、`inbox_scan`、掛監聽）
**逐項都是 hook 已經印過的東西**。兩份都在講同一件事時，**留下會自己更新的那一份**——
hook 是算出來的，散文會過期，而過期的散文讀起來跟正確的一樣。

只有兩件 hook 印不出來的事留在這裡：

- **收件匣不必掛載，也沒有槽可以佔（P4，2026-08-15，`push-lifecycle/issues/07`）。**
  收件匣的監聽腳本已經刪掉，三個 implementer 槽也是。**票怎麼送到你手上**：
  回合結束時 `stop_gate.sh` 自己讀 `inbox_scan`，指名給 `decider` 的票會擋住你收尾；
  開場時 brief 也會印一次。**兩個都不需要任何行程活著。**

  **這一整節先前有半頁在講「重掛哪一種寫法」「`exit 2` 是刻意的」——那些現在一個字都不成立。**
  留下的是它們的教訓，而它換了形式：**唯一的位址是 `decider`，而角色的 fallback 就是它**
  （`session_role.py`），所以**沒有命名的 session 也收得到票**。
  面板名字現在是給人看的，不再決定任何事。

  **仍然要掛的只剩一個，而它與票無關**：`./tools/telegram_watch.sh`
  ——那是使用者不在電腦前時唯一的管道，`stop_gate.sh` 仍然會在它沒掛上時擋你
  （2026-08-08 那次它在 00:07 死掉，路上 11:33 問的問題到 13:56 才被看到）。
- **沒有票在等你不代表沒事做**——讀 `.scratch/QUEUE.md` 的「冷啟動接手」段，
  不需要任何監聽也不需要讀對話紀錄。

現在有哪些 session 在跑、各自的角色依據是什麼：`./tools/roster.py`
（從 `/proc` 與 client 自己的 registry 推導，不讀任何名單）。
**它不再回答「誰在崗」——P4 之後沒有「崗」這個東西**，只有一個位址與幾個在跑的行程。

## 根目錄的 `AGENTS.md` 已經刪掉（使用者，2026-08-13）——**不要重新建立它**

**本檔是唯一的規則書。** 根目錄曾經有一份給 Codex 的手寫摘要，
**而它被刪掉的理由不是 Codex 合作結束，是它反覆被寫錯**：
使用者的原話是「**又有人誤觸，把他砍掉，不然一直寫錯東西進來**」。

**它的失敗形狀就是本檔反覆記的那一條**：

> 兩份都在講同一件事時，**留下會自己更新的那一份**——散文會過期，
> 而**過期的散文讀起來跟正確的一樣**。

那份摘要是**手寫的**，本檔自己當時就寫著「它不會自己跟上」。
而 Codex 合作 2026-08-11 結束之後它**沒有讀者、只有編輯者**
——實作端在做別的票時順手往裡面補規則，於是它成為一個只會累積錯誤的地方。

### 但那次量測要留著，因為下一個人會提案同一件事

**如果將來真的要給第二個 client 一份入口檔，不要用 symlink**，理由是量過的：

```
CLAUDE.md（今天）                70028 bytes
Codex 的 project_doc_max_bytes   32768 bytes（預設）
→ 被靜默切掉的是：時區（標「必讀」）／模型分派／教練決策／Agent skills（整套跨 session 協定）
   ／Commit 規範／安全提醒／**Production DB Hard Guard**
```

**Full Access 剛好解鎖的是 `app.db`，而被切掉的就是守它的那一節。**
**一份被截斷的規則書讀起來跟完整的一樣**，而檔案自己警告不了自己的尾巴被切掉。
（`docs/agents/legacy/2026-08-11-PORTING-pull-era.md` §5.5 留著這一格的移植版本——**那份是 PULL 時代的，已封存**。）

**2026-08-10 的另一半也留著**：當時 repo 沒有那個檔案、`~/.codex/AGENTS.md` 是 0 bytes，
所以**一個 Codex session 從來沒讀過本檔的任何一行**——它持有槽位、被 stop gate 擋下、
被逐字告知票號，然後只把票號回報給使用者。**它不是不聽話，它沒有這本規則書。**

### 刪掉的時候一起刪的，以及沒有東西會抓到你重新建立它

```
AGENTS.md                                  ← 檔案本身
tests/test_agents_md_fits_the_doc_limit.py ← 它整個主題就是守那個檔案的 32KB 上限
```

**`tests/test_claude_md_points_at_files_git_actually_has.py` 抓不到這一格**，
而理由寫在它自己的 docstring 裡：它的判準**拒絕沒有 `/` 的 token**
（「in CLAUDE.md is always a bare reference to a file by name rather than a path to it」）。
**所以本檔提到一個不存在的根目錄檔名時，沒有任何測試會紅。**
**這一段就是那個缺口的替代品，而它只是散文——所以不要重新建立那個檔案。**

## 回應語言：繁體中文（台灣用語）

**對使用者的回應一律用繁體中文**，而且是自然的台灣中文，不是翻譯腔——
術語用台灣慣用的（「程式碼」不是「代碼」、「函式」不是「函數」、「快取」不是「緩存」、
「除錯」不是「調試」、「最佳化」不是「優化演算法」那種直譯）。技術識別字（函式名、
檔名、指令、`Status:` 這類 header 值）**保持原文**，不要翻譯。

**這條 2026-08-08 才補進來，因為它先前只存在於使用者的預期裡**：使用者問「這個沒備註在
CLAUDE.md 嗎」，查過 `CLAUDE.md`、`.claude/settings*.json`、`docs/agents/` **全都沒有**，
而那正是接手的 session 一路用英文回應的原因。**只存在於對話裡的約定，下一個 session 不會知道**——
這與本檔其他地方記錄的失敗形狀是同一個。

**邊界：這條只管「對使用者說話」，不改既有的書寫慣例。** 不要順手把下列翻成中文：

| 用中文 | 維持原本慣例 |
|---|---|
| 對使用者的回應 | **commit 訊息用英文**（現行慣例，見 `git log`） |
| `.scratch/` 的票（Decision／Resolution／Review） | **程式碼註解與 docstring 用英文** |
| `docs/` 的規劃、報告、agent 文件 | 測試名稱、變數名、log 訊息 |

看到這條就把 commit 訊息改成中文，是把一條偏好誤讀成全域改寫——**那種「順手多做的一件事」
正是本 repo 要求裁決端明寫「不要做什麼」的原因**。

## 專案結構與模組分工
- 後端程式在 `app/`：包含 FastAPI 路由、服務層、資料模型。
- 後端測試在 `tests/`，使用 `pytest`。
- 前端程式在 `frontend/src/`（React + Vite），前端測試在 `frontend/tests/`。
- 規劃文件在 `docs/plans/`；歷史規劃文件（Codex 時代）在 `docs/plans_legacy/`；產品與系統參考資料在 `docs/refs/`；分析報告在 `docs/report/`。
  **`docs/plans/` 的敘述與量測是有效的歷史紀錄，但它的 checkbox 與「待決／後續」段落是快照，沒有人維護。**
  2026-08-06 起工作追蹤移到 `.scratch/<feature>/issues/`（13 份 plan 裡 11 份寫在那之前）。
  **要找「還沒做完的事」就讀 `.scratch/QUEUE.md`，不要讀 plans 的未打勾項**——
  2026-08-09 實測：`2026-08-02-tiz-dose-gate.md` 列為「待使用者決定」的 TiZ 基線衝突，
  **08-06 就解決了**，而裁決端差點把它當成現況送到使用者面前（`training-system/issues/01`）。
- 本機資料庫為 SQLite（`app.db`），屬開發資料，不應視為正式資料來源。

## 任務切入路徑
依任務類型從這些路徑開始，一次讀一個 feature slice（API -> service -> test），優先用目標目錄的 `rg`，避免整個 repo 掃描：
- Auth / Sync：`app/api/auth.py` -> `app/api/sync.py` -> `app/services/sync_service.py` -> `tests/test_sync_strava.py`
- Dashboard / 指標 / Performance：`app/api/dashboard.py` -> `app/services/performance_service.py` -> `app/services/metrics_service.py` -> `tests/test_metrics_dashboard.py`
- 課表生成 / Replan：`app/api/plans.py` -> `app/services/planner_service.py` -> `app/services/rolling_planner_service.py` -> `app/services/plan_progress_service.py` -> `tests/test_plan_generation.py`
- 預測 / 模型：`app/services/prediction_service.py` -> `app/services/model_effectiveness_service.py` -> `tests/test_prediction_service.py`
  （P2 模型線兩個子模型已於 2026-08-09 退役，量測與理由見 `.scratch/p2-model-retirement/`；
    這一行剩下的是規則式的 eFTP 推估與週期成效回顧，不是 ML。）
- 前端 UI：`frontend/src/App.jsx` -> `frontend/src/components/` -> `frontend/src/lib/` -> `frontend/tests/`
- 歷史規劃文件只開與當前任務相關的 `docs/plans_legacy/` 檔案。

## 低訊號路徑（非必要不讀取）
- `.venv/`、`frontend/node_modules/`、`.worktrees/`、`**/__pycache__/`
- `app.db` 與各種 `*.db` 備份檔（視為資料，不是文件）
- `app/config/p2_models/`、`docs/*.png`、build 產物、快取、log、coverage 輸出

## 建置、測試與開發指令
- `make setup`：一次安裝前後端相依套件。
- `make backend-dev`：啟動後端開發伺服器（含 reload）。
- `make frontend-dev`：啟動前端開發伺服器。
- `make test-backend`：執行後端測試（`pytest -q`）。
- 後端單檔/局部測試請優先使用 `.venv/bin/pytest -q`（避免使用系統 Python 的 pytest）。
- `npm --prefix frontend run test -- --run`：執行前端測試。
- `make verify`：執行完整驗證（前後端測試 + Python compile）。
- 常用 API 操作：`make backfill DAYS=180`、`make incremental`、`make p2-train`。

## 程式風格與命名規範
- Python 使用 4 空白縮排，優先補上 type hints。
- 命名：函式/變數用 `snake_case`，前端函式/變數用 `camelCase`，React 元件用 `PascalCase`。
- 請保持「路由薄、服務層厚」：業務邏輯放在 `app/services/`。
- 檔名遵循既有慣例：`*_service.py`、`test_*.py`、`*.test.js`。

## 測試準則
- 任何行為變更都需補對應測試（API 回應、排課邏輯、模型 gate、前端顯示）。
- 中間 commit 只需執行受影響那一側的測試（後端改動跑 `make test-backend`，前端改動跑 `npm --prefix frontend run test -- --run`）。
- 合併回主分支前執行 `make verify`（前後端測試 + Python compile）。
- 若改動影響打包流程，額外執行：`npm --prefix frontend run build`。
- **「我 grep 過這個檔案沒有寫入」不等於「這條路徑不會寫入」。** 2026-08-06 同一天踩到兩次：
  ① `weekly_report.py` 自己一行寫入都沒有，但 `SessionLocal()` 連帶呼叫 `ensure_schema()` → `create_all()`；
  ② 同一個檔案透過 `resolve_planning_ftp` → `estimate_ftp_recommendation` → `load_or_build_ftp_profile`，
  在快取過期時打出 `INSERT`——**三層之外的模組**。兩次都是**檔案層級的稽核冒充路徑層級的稽核**。
  要主張「這是純讀取」，就得跟著呼叫鏈走一遍，或**直接用唯讀連線跑一次讓它自己failed**——
  後者便宜且不會漏，實測就是這樣抓到第二次的。
- **`rg` 的 `-r` 是 `--replace`，不是「recursive」（rg 本來就遞迴）。** 2026-08-07 同一個 session 用它
  製造了**兩個信心十足的錯誤結論**，而兩次的輸出都長得像正常的 grep 結果：
  ① `rg -rn "\bphase\b" frontend/src/` → 印出 `n: workout.n || plan.status`，於是結論「前端沒有讀 `phase`」
  ——實際上 `App.jsx:171` 正在讀，**`-r n` 把每個 `phase` 換成了字面的 `n`**。
  ② `rg -rn "uppercase" frontend/src/` → 印出 `text-transform: n;`，於是結論「沒有 `text-transform: uppercase`」
  ——實際上 `App.css:1127` 就是卡片標題變大寫的來源。
  **兩次都是「我用來否證的工具把我要找的字抹掉了」。** 規則：**用 grep 下否定結論之前，
  先確認指令本身沒有改寫輸出**——最省事的檢查是「這個結果裡應該出現的字，有出現嗎」。
  兩次都是實作端先查到並寫回，不是我自己發現的。

## Agent 預設工作流程
- 功能級 / 版本級任務，預設依序執行：`分析 -> 寫計畫 -> 寫測試 -> 實作 -> 複核計畫 checkbox -> 提交 -> 合併主分支 -> 清理 worktree`。這一整串流程視為一次完整任務。
- 範圍明確的小型修改（單檔 bugfix、文案、設定調整、小幅 UI 修正）可省略正式計畫文件，直接測試、實作、提交即可。
- 不需要等待使用者逐步提醒；只要任務範圍明確，agent 應主動把整個流程做完。
- 若已有計畫文件，實作前仍需先核對計畫內容與目前程式狀態，確認沒有明顯缺口或過時假設。
- 行為變更採 red-green：先寫會失敗的測試，再寫最小實作使其通過。文件、文案、設定、已有測試覆蓋的純重構可跳過「先寫失敗測試」，但完成後仍需跑既有測試確認綠燈。
- 完成後必須回頭逐項檢查計畫中的 checkbox、確認已執行或明確標記未完成原因。
- 若使用者要求「處理完整個版本 / 任務再通知」，agent 應在完成提交、合併主分支與必要驗證前，不以「已完成」回報。
- 若使用 worktree 開發，合併主分支後必須清理已完成任務的 worktree 與對應 branch；除非使用者明確要求保留，不得遺留廢棄 worktree。
- 遇到下列情況應中斷並詢問使用者：需求衝突或不明確、無法安全假設的阻塞、高風險的測試 / 合併 / 資料操作、可能覆蓋使用者未提交變更的 worktree 衝突。

## 不一致要說出來，不要安靜地調整（同一條規則的第四次）

**跟規格、處方或既有狀態不一致時，可以不服從——但不可以安靜地自行調整。**
把落差**顯示出來**等人決定，不要把數字改到看起來對。

這條在本 repo 已經以四種形式出現過，每次被違反都有可量測的代價：

| 日期 | 形式 | 代價 |
|---|---|---|
| 2026-08-02 | `COACH.md` 劑量閘門定調「閘門不阻止排課也不自動修正，修正是排課器的職責」 | **當時只落實在那一個閘門上**，沒有推廣——所以後面三次才會重演 |
| 2026-08-02 | 共用工作樹裡發現他人未提交變更，卻回報測試全綠 | 一份不乾淨的驗證被當成乾淨的。規則：只 `git add <file>`，並在回報中寫明「因他人未提交變更，`make verify` 無法乾淨執行」，附自己影響範圍內的結果 |
| 2026-08-06 | 三層閘門各自安靜地把週劑量從 45 削到 28，且無任何歸因欄位 | **一整個 context 的考古**才見底。已升格為 `COACH.md` §13 |
| 2026-08-06 | 跨 session 交接規格時自行取捨落差 | 訂為「**落差只列不裁**」：寫進 `.scratch/` 的 issue、`Status: needs-triage`、`Owner: decider`，然後**繼續做不受影響的部分，不要停等** |

**各情境的正確動作**：程式裡把落差算出來放進 explain payload／UI 顯示，但**不改結果**；
驗證與 git 上誠實說明無法乾淨執行；規格交接寫成 issue 等決定。

**自我檢查**：如果你的改動讓數字變好看了，而**沒有任何人做過那個決定**，你就正在違反這一條。

## 多 session 併行開發（必須用 worktree）

**這是官方支援的做法**，不是變通：見 [Run parallel sessions with worktrees](https://code.claude.com/docs/en/worktrees)。
但要照官方的方式做，不要手工重建工具已有的機制。診斷全文見
`docs/report/2026-08-02-multi-session-worktree-workflow.md`。

- **同一個 repo 目錄同時有多個 session 開工時，一律使用 worktree**，不要共用同一份 working tree。`git branch` 只切 HEAD，未提交的變更會跨 branch 帶著走，兩個 session 會互相看到、互相覆蓋對方做到一半的檔案。
- 這條規則的事故分流與「為什麼不加 hook」的裁決，見 [`docs/agents/cross-session-decisions.md`](docs/agents/cross-session-decisions.md)「共用主樹上的 commit 衛生」。
- **開工前先看誰在跑**：`./tools/roster.py`。只寫程式、不碰票的 session 到這裡就夠了。
  它為什麼是唯一入口、槽位與監聽狀態怎麼讀，搬到了
  `docs/agents/cross-session-decisions.md`「開工前先看誰在跑」——**要接票、要被指派、
  或要當裁決端時才需要讀那一節。**
- 建立方式優先用內建的：
  ```bash
  claude --worktree <name>      # 或 -w；建在 .claude/worktrees/<name>，branch 為 worktree-<name>
  ```
  它會在退出時自動處理清理（乾淨就刪；有東西會問你），也支援 session 中途用 `EnterWorktree` / `ExitWorktree` 進出。
  需要指定既有 branch 或放到 repo 外時才手工 `git worktree add`。
- **`.claude/settings.json` 已設 `worktree.baseRef: "head"`，不要改回預設。** 預設的 `"fresh"` 會從
  `origin/<default-branch>` 開分支，而本 repo **沒有 `origin`** —— 唯一的 remote 是 `usb`，且 master
  已領先它 198 個 commit。用預設值會拿到一個落後近兩百個 commit 的起點，而且是**安靜地**失敗。
- **權限模式現在住在會 commit 的那個檔案裡，所以主樹與 worktree 一致**（2026-08-12 起）：
  `.claude/settings.json` 的 `permissions.defaultMode` 是 **`auto`**，
  而 `.claude/settings.local.json` 已清成 `{}`。
  **合併順序是 `userSettings` → `projectSettings` → `localSettings`，後者覆蓋前者**
  ——所以只要 local 那個檔又寫回 `defaultMode`，project 的值就**安靜地**失效，
  而 worktree 拿不到 local（它被 gitignore 且**不在 `.worktreeinclude` 裡**），
  於是兩邊又會分岔。**要改預設模式就改 `settings.json`，不要改 local。**

  **這一段 2026-08-12 之前寫的是「主樹的 session 在 `bypassPermissions` 下跑」，而那句是假的**：
  當天從 CLI binary 量到

  ```
  settings defaultMode "bypassPermissions" ignored for a VS Code-owned session
  without the allow-bypass setting
  ```

  **VS Code 擁有的 session 直接忽略 `bypassPermissions`**（除非另外給 `allowBypass` 同意），
  所以主樹那個設定從來沒有生效過——當時實際跑的是 `auto`。
  **它的失效是靜默的，設定檔看起來完全正常。**

  `auto` 與 `bypassPermissions` 不是寬鬆程度的差別，是**有沒有那一層**的差別：
  `auto` 用一個 classifier 逐個工具呼叫判斷，規則分四類
  （`allow` / `soft_deny`：破壞性動作除非意圖明確／`hard_deny`：**明確授權也推不動** / `environment`），
  `bypassPermissions` 則全部直接放行、沒有東西可調。

  2026-08-07 曾實際造成困惑（保留當紀錄）：worktree 裡的 session 改不了
  `.claude/settings.json`（被分類器擋），主樹的同一個檔案改得動，
  **看起來像權限不一致，其實是兩邊載入的設定不同**。
  要不要放寬到 `bypassPermissions`（含 VS Code 需要的 `allowBypass`）是**放寬權限**的決定，
  屬於使用者，不要由 agent 順手加。
- **`.worktreeinclude`（repo 根目錄）會把符合 pattern 且被 gitignore 的檔案帶進 `claude --worktree` 建的 worktree。** 目前只帶 `.env`。
  **它對 `git worktree add` 不生效**——那是 git，不認識這個檔案。
  **這一行 2026-08-10 之前寫的是「帶進每個新 worktree」，而那是量測為假的**
  （`planner-two-modules/issues/13`）：實作端手工開樹幾乎都用 `git worktree add`，
  於是那些樹**沒有 `.env`**，所有設定走預設值。
  代價是可指名的：`tests/golden/planner_prescription/` 是在一棵沒有 `.env` 的樹上釘的，
  **主樹十個場景裡有七個從那天起就是紅的，而它紅了一整天沒有人看到**，
  因為每個 session 都在 worktree 裡跑 `make verify`。
  現在 `make verify` 開頭會印出這棵樹有沒有 `.env`，而 golden 自己封住了 `TRAINING_FTP`。
  **「兩種建樹方式拿到不同的環境」本身沒有錯，錯的是它先前分不出來。**
  `node_modules` 不用它（太大），改用 symlink，見下節。

### 整合順序：先併入、再驗證、最後 `--ff-only`（最重要的一條）

**驗證要在一條沒人能移動的 ref 上做。** 在共用的 master 上驗證，就是把一段驗證時間變成臨界區，
而 master 在這期間會被別人推進 —— 2026-08-02 實際發生：一次驗證跨越了隔壁 session 的 **6 次 merge**，
測試全綠但結果無效，而且**沒有任何機制提示它已經無效**。

```bash
WT=/abs/path/to/.worktrees/<task>     # 一律絕對路徑，見下面「不要依賴 cwd」
REPO=/abs/path/to/repo

# 1) 在自己的 worktree —— 自己的 branch，沒有別人動得到
git -C "$WT" commit ...       # 先提交。verify 驗的是工作區，但你要合併的是 commit
git -C "$WT" merge master     # 方向是「把 master 併進來」，不是反過來
cd "$WT" && make verify       # 驗的是自己的 branch，不是共用的 master

# 2) 進主樹，數秒完成
git -C "$REPO" merge --ff-only <branch>

# 3) 清理 —— 不加 --force
git -C "$REPO" worktree remove "$WT" && git -C "$REPO" branch -d <branch>
```

**整段一律用 `git -C <絕對路徑>`，不要依賴 cwd**（2026-08-09，`session-workflow/issues/21`
與 `issues/35`）。實際發生：有一輪把 `git merge --ff-only <branch>` 寫在 `cd <worktree>` 之後，
於是那條指令**在該 branch 上合併它自己**，回報 `Already up to date.`。
**那是 `Already up to date.` 的第二種成因**——本節下面把它列為「忘了 commit」的紅旗，
而這一種讀起來一模一樣，卻是「站錯樹」。
與本檔「cwd 不保證跨指令留存」是同一條，只是那一節目前只講測試、沒講 git。

- **`--ff-only` 是重點，不要換成 `--no-ff`。** 若 master 在你驗證期間被推進過，它會直接報錯 ——
  這是你要的「大聲失敗」。回去 `git -C "$WT" merge master`（通常無衝突），再試一次。
  用 `--no-ff` 則會靜默產生一個未經驗證的 merge commit。
- **但輸掉之後不一定要重跑 `make verify`。先問一個機械問題**（2026-08-09，
  `session-workflow/issues/35`；五個 session 併行時實測連輸五次，每輪 verify 50–64 秒，
  而 master 推進得比這更快）：

  ```bash
  BASE=$(git -C "$WT" rev-parse HEAD)          # 你驗證的那個 commit（驗證前後相同的那個）
  MASTER=$(git -C "$REPO" rev-parse master)    # 釘住！diff 與 merge 必須是同一個 master
  git -C "$REPO" diff --name-only "$BASE...$MASTER" \
    | grep -vE '^(\.scratch/|docs/|CLAUDE\.md$|COACH\.md$|CONTEXT\.md$|FITTER\.md$|TRAINING_STATE\.md$)'
  ```

  **輸出為空 → 那次 `make verify` 仍然有效**，直接 `git -C "$WT" merge "$MASTER"` 再 `--ff-only`，
  不必重跑。**非空 → 照舊重跑**（「文字不衝突 ≠ 語意不衝突」）。

  **或直接跑 `./tools/needs_reverify.sh <worktree>`**（2026-08-10，`session-workflow/issues/62`）
  ——上面這段的可執行版本。`exit 0` 是**不必重跑**（所以它能 `&&` 接後面的 merge），
  `exit 1` 是要重跑並列出是哪些檔案，兩種都印出釘住的那個 `$MASTER`。
  底下三個陷阱（三個點、SHA、具名豁免清單）都封在 `tests/test_needs_reverify.py` 裡，
  包含一條「改成兩個點就會紅」的測試。**這一節仍然是判準的出處**，工具只是不用手抄。

  **`--integrate <worktree>` 會在答「不必重跑」時,接著把 merge 與 `--ff-only` 做完**
  ——**在同一次執行裡**,因為 race 實際輸在「讀完答案到打下一條指令」那 30–60 秒
  (2026-08-10 實測連輸七次)。它**不會重試**、git 的 exit code **原樣傳出**,
  答「要重跑」時一個 git 指令都不會下。要再試就再跑一次工具:**重問布林,
  不是拿一個已經過期的 SHA 重試**。

  **`exit 3` 是「什麼都沒整合」,而它是審票者用這個工具跑出來的**(`issues/62`)。
  情境就是本節下面那個事故:**分支沒有任何新 commit(忘了 commit)**,於是
  `git merge --ff-only` 印 `Already up to date.` 並回 0。**工具原本會在那句紅旗正下方
  印一行「合併完成」**——而那行回答的正是讀的人真正在問的問題(「我的東西進去了嗎」),
  答案是錯的。現在它跨 `--ff-only` 比對 master 的 HEAD:沒動就 `exit 3`、印紅旗、
  並準備好 `git log <SHA>..<branch>` 給人貼。**上游那個布林抓不到這一格**
  ——布林問的是 master 動了什麼,而這個情境裡 master 什麼都沒做錯。

  **`$MASTER` 要釘成 SHA，第二步的 merge 也要用它，不要寫 `merge master`**（2026-08-09，
  `readiness-signals/issues/14` 的審票者指出）。理由是這條捷徑**讀了 master 兩次**：
  一次在 diff、一次在 merge，而兩次之間 master 可以再動。用分支名的話：

  ```
  T1  diff BASE...master  -> 空，結論「verify 仍然有效」
  T2  別人把 master 推到 B（你沒有檢查過 B）
  T3  git merge master    -> 你的分支現在含 B
  T4  git merge --ff-only -> 成功，因為你的分支確實領先 master
  ```

  **`--ff-only` 沒有失敗，而它本來就不該失敗——你的分支真的領先。**
  失去的是那個訊號的意義：**`--ff-only` 的大聲失敗依賴「你合併進來的 master
  就是你檢查過的那個 master」**，而 `merge master` 讓那個依賴在兩次讀取之間破掉。
  釘成 SHA 之後，T4 若 master 已經是 B 就會**再失敗一次**，於是你回到迴圈開頭重新檢查 B
  ——那正是要的。**這一格與「`--ff-only` 不要接 pipeline」是同一族**：
  用來確認的東西把訊號洗掉了，只是這次洗掉它的是一個變數而不是一個 filter。

  **`$BASE...master` 是三個點，而點的數目是這條規則的全部**（2026-08-09，
  `session-workflow/issues/38`）。三個點等於 `git diff $(git merge-base BASE master) master`
  ——**只看 master 那一側**。兩個點是「比較兩個端點」，而 `BASE` 已經含你自己的改動，
  於是**你碰過的每一個檔案都會出現在輸出裡**，這條規則對任何程式改動都永遠回答「要重跑」。
  它上線後有三張票，**在改成三個點之前一次都沒能成功說出「不必重跑」**。

  實測（真實歷史，同一組 hash 兩種問法）：

  ```
  BASE=e56f234  master=4cf3b57
    兩點： tests/test_documented... tests/test_new_issue.py
           tests/test_roster_tells_never_armed... tools/new_issue.sh tools/roster.py
    三點： tests/test_documented... tests/test_new_issue.py tools/new_issue.sh tools/roster.py
                                   ↑ 掉出來的那一個是「我自己改的」，其餘四個是 master 真的動了
  BASE=6cee8e1  master=f44d855      （master 期間只動 .scratch/）
    兩點：(空)   三點：(空)          ← 兩種都對，這種情況才是規則原本想服務的
  ```

  **豁免清單是具名的，加任何一項都是一次新的裁決。**
  `tests/` 與 `tools/` 刻意不在裡面——測試改動會改變 `make verify` 的結果，那正是要重跑的情況。

  **`README.md` 也刻意不在裡面**（2026-08-09，`session-workflow/issues/37`）。
  它看起來與其他五個根目錄 `.md` 同一類，**但有三個地方真的讀它的內容**：

  ```
  tests/test_repo_verification_workflow.py:36   readme = (ROOT / "README.md").read_text()
  tests/test_db_guard.py:259                    readme = (PROJECT_ROOT / 'README.md').read_text(...)
  tests/test_db_guard.py:274                    readme = (PROJECT_ROOT / 'README.md').read_text(...)
  ```

  所以**不要**把清單改成「根目錄 `*.md` 全部豁免」——那會連 `README.md` 一起豁免，
  而那個方向的錯是**靜默的**（該重跑而沒重跑）。
  **「看起來像文件」與「沒有測試讀它」是兩件事，只有後者能豁免**，
  而路徑前綴表達不了這個區分，具名清單可以。

  **這不是判斷，是布林值**：問的是「有沒有任何非文件檔案改變」，不是「這個改動會不會影響我」。
  一旦允許判斷，第一次判斷錯會是靜默的。

  **`.scratch/` 能豁免的理由是結構性的：除了 `QUEUE-archive.md`，沒有任何測試讀真的 `.scratch/`。**
  這句話要能被重新驗證，不要相信它：

  ```bash
  # ① 沒有任何測試讀真的 `.scratch/`
  rg -n "REPO / '\.scratch'|PROJECT_ROOT / '\.scratch'" tests/                      # 應該只有 archive 那一行
  # ② 具名那五個沒有測試讀，而 README.md 有（它被排除的理由）
  rg -n "read_text|open\(|\.read\(\)" tests/ frontend/tests/ \
    | grep -iE "CLAUDE\.md|COACH\.md|CONTEXT\.md|FITTER\.md|TRAINING_STATE\.md|README\.md"
  ```

  **② 的輸出應該只有 `README.md` 那三行。**
  出現其他五個之一 → 把它從清單移除，不要只加註記。
  `README.md` 那三行消失 → 它的排除理由沒了，那時才輪到討論要不要加它。

  **2026-08-09 之前它不成立**：當時的槽位測試（P4 已隨槽位一起刪除）有兩條把探針寫進真的
  `.scratch/`，於是**每一次 `make verify` 都建出
  `.scratch/zz-slot-probe/issues/01-probe.md`（`Owner: implementer-2`）再刪掉**——
  那就是 `session-workflow/issues/22`「有東西一直叫醒 implementer-2，但檔案看的時候已經不在、
  git 裡也從來沒有過」的真正成因，而那張票當時歸因於一個假想的手動探針。
  兩條測試已改用 `tmp_path` 假樹（`issues/35`）。**如果上面那條 `rg` 有輸出，這條豁免就不成立，
  要回頭重想，不要只是加註記。**
- **這條規則的理由在 2026-08-02 當天就變了一次，但結論沒變。** 原本的論證是
  「`make verify` 要 6–9 分鐘，不能佔住 master 那麼久」。同日 `05880fd` 把測試 fixture 從
  「每個測試重建 schema」改成「清空資料列」，**全程 `make verify` 從 10 分 06 秒降到 33 秒**
  （後端 1696 個測試 26.79s）。
  於是「臨界區很長」這個前提消失了 —— **但流程不變**，因為 `--ff-only` 真正買到的不是時間，
  是**輸掉 race 時會大聲失敗**。33 秒一樣塞得下別人的一次 merge，而 `--no-ff` 在那 33 秒裡
  照樣會靜默產生未經驗證的 merge commit。**跟耗時無關的那一半，才是留下這條規則的理由。**
- merge commit 不會消失，它出現在**分支這一側**（`Merge branch 'master' into <branch>`），分支拓樸仍在。
- **`--ff-only` 回報 `Already up to date` 是紅旗，不是成功。** 它表示你的分支相對 master 沒有任何
  新 commit —— 十之八九是**忘了 commit**（改動只在工作區或只 staged）。看到它就停下來查
  `git log master..<branch>`，不要當成「合併完成」繼續往下清理。
- **`git worktree remove` 不要加 `--force`。** git 內建的檢查就是你的安全網：
  ```
  fatal: '.worktrees/x' contains modified or untracked files, use --force to delete it
  ```
  實測（2026-08-02）：**只有 symlink 的乾淨 worktree，不加 `--force` 就能移除**（exit 0）；
  唯有存在未提交變更時才會被擋（exit 128）。也就是說 `--force` 對本流程**從來就不需要**。
  被擋下來時先看它在保護什麼，不要反射性加 `--force`。

**`--ff-only` 與 `git worktree remove` 之間不要放 pipeline。** 2026-08-08 實際發生：

```bash
git merge --ff-only <branch> 2>&1 | tail -2 && git worktree remove ... && git branch -d ...
```

**`cmd | tail` 的 exit code 是 `tail` 的，永遠 0**，所以 merge 失敗了而 `&&` 照常往下跑，
`git worktree remove` 刪掉了一個**還沒合併**的 worktree。擋下來的是 `git branch -d`
（`not fully merged`），分支還在、commit 一個沒丟，`git worktree add <path> <branch>` 全部回來。

**`--ff-only` 真正買到的東西是「輸掉 race 時大聲失敗」，而那個訊號只走 exit code。**
任何 pipeline（`| tail`、`| head`、`| grep`）都會把它換成 filter 的 exit code。
規則：**要看輸出就先跑完再看，或用 `${PIPESTATUS[0]}`，不要把它接在 `&&` 前面。**
這與本檔「`rg -r` 把要找的字抹掉」是同一族——**用來確認的工具把訊號洗掉了**。

**這一條寫在 `--ff-only` 底下，但它跟 `--ff-only` 無關——任何要看 exit code 的指令都中。**
2026-08-11 實際踩到（`session-workflow/issues/64` 的審票者）：`make verify 2>&1 | tail -40`
**exit code 是 `tail` 的（永遠 0），而後端 2602 條的計數也被截在視窗外**——
於是那一輪 verify 既沒有 exit code 也沒有條數，**兩個都是靜默的**。
第二次寫成 `> file 2>&1` 再 `echo $?`，數字才是真的。
**`make verify` 是最常被這樣接的那一個**，因為它的輸出很長，而那正是想接 `| tail` 的理由。

**2026-08-13 起 Bash 層有一個閘門擋這個形狀**（`tools/pipeline_guard.py`，掛在
`PreToolUse` / `^Bash$` 的第二個條目，與守 `app.db` 的 `kill_guard` 並列）。
判準是**連言**：清單上的指令（`make verify`／`make test-backend`／`git merge`／`pytest`／
`npm … test`／`needs_reverify.sh`／`close_ticket.sh`／`push_one.sh`）**餵給**清單上的接收端
（`tail`／`head`／`grep`／`sed`／`awk`／`wc`／`cut`／`less`）才擋，所以
`ls | head`、`git log | head`、`rg foo app/ | head` 一律放行——**一個會擋掉正確寫法的閘門
比沒有閘門糟**。上面那三種寫法（`${PIPESTATUS[0]}`、`set -o pipefail`、先 `> file 2>&1` 再看）
它都放行，而擋下來時它會印出可以直接貼的替代寫法。

**但這兩節仍然是主要防線，而理由與 `kill_guard` 那一節完全相同：閘門的清單是列舉的，
不是推導的。** 它看不到巢狀 shell（`bash -c "make verify | tail"`）、
看不到展開後才出現的管線（`$CMD | tail`）、也看不到不在清單上的指令
（`./tools/verify_lock.sh … | tail` 就不在）；**2026-08-02 那次連管線都沒有**
（漏 commit，`--ff-only` 印 `Already up to date`），任何管線判準都看不見它。
完整的「蓋不到什麼」寫在 `tools/pipeline_guard.py` 的 docstring 裡。
**以為已經擋住比散文危險。**

**這三條是同一次事故的三個環節**，2026-08-02 實際發生：背景指令只寫了
`git add && git merge master && make verify`（漏掉 commit）→ `--ff-only` 回報 `Already up to date`
而我當成成功 → `git worktree remove --force` 把一小時的工作連同 worktree 一起刪掉。

救回來的方式：`git add` 過的內容會以 blob 存進**共用的** `.git/objects`，worktree 刪除後仍在，
只是變成 unreachable：

```bash
git fsck --unreachable | grep blob                  # 列出候選
git cat-file -p <sha> | grep "<你認得的字串>"        # 逐一比對找出是哪個檔
git cat-file -p <sha> > <path>                      # 還原
```

**但這只在你 `git add` 過才有效。** 純編輯未 staged 的內容不會進物件庫，刪了就是真的沒了。
還原前先確認那些檔案在你離開期間沒被別人改過（`git diff --stat <你的基準> master -- <files>`），
否則直接覆寫會蓋掉對方的工作。
- 回報時附上驗證的 commit（`git rev-parse --short HEAD`），並確認驗證前後 HEAD 相同。
- **主樹（repo 根目錄）永遠停在 master。** 不在主樹上開發，也不長期停在 feature branch。
- **絕不在 worktree 裡簽出 master**（`git worktree add ... master` 或 worktree 內 `git switch master` 都不行）。
  git 的硬限制是同一個 branch 只能被一個 worktree 簽出，一旦有人把 master 簽走，其他人全都無法整合
  （`fatal: 'master' is already used by worktree at ...`，2026-07-31 實際發生）。
- 不要用 `git push . HEAD:master` 之類的繞道，那會讓對方的工作區與 HEAD 不一致。

### 合併鎖

**目前沒開，所以動手的 session 什麼都不必做。** 機制、啟用條件與理由搬到了
`docs/agents/cross-session-decisions.md`「到三個以上要開合併鎖」——**要接票或當裁決端時才讀那一節。**

### worktree 裡怎麼讀真實資料

**worktree 沒有 `app.db`。** `*.db` 被 gitignore，而 `.worktreeinclude` 刻意不帶它 ——
第二份拷貝就是第二個真相，而且你寫進去的那一份會隨 worktree 被移除而消失。

因此**凡是碰真實資料的任務（跑週報、查錨點、資料除錯）預設在主樹做**，那不是違反
「不在主樹上開發」，那些工作的資料本來就只在那裡。真要從 worktree 讀，兩種方式：

```bash
# 1) 純讀取：繞過 ORM 與 guard，用絕對路徑 + mode=ro，寫不進去
python -c "
import sqlite3
c = sqlite3.connect('file:/home/tsengwh/20260223-FTP-trainning/app.db?mode=ro', uri=True)
print(c.execute('SELECT count(*) FROM activities').fetchone())"

# 2) 要跑 app 程式碼（service / ORM / 週報）：複製到 /tmp，指向副本
cp /home/tsengwh/20260223-FTP-trainning/app.db "$SCRATCH/app_copy.db"
DATABASE_URL="sqlite:///$SCRATCH/app_copy.db" python -m app.tools.weekly_report
```

- **不要把 `DATABASE_URL` 直接指向 `app.db`** —— guard 會擋下
  `RuntimeError: Protected app.db is blocked in dev context`，**在主樹與 worktree 都一樣**。
  （2026-08-02 之前不一樣：guard 用路徑相等比對，而 `_PROTECTED_PRIMARY_DB_PATH` 錨在 `PROJECT_ROOT`，
  所以從 worktree 執行時保護的是該 worktree 那個不存在的 `app.db`，主樹的真檔案毫無防護 ——
  實測 `SessionLocal()` 一路走到 `create_all()` 打在真 `app.db` 上而靜默放行。
  已改為比對**檔名**，見 `app/db.py` 的註解與 `tests/test_db_guard.py`。）
- 副本放 `/tmp` 或明確命名的 `app_debug_copy.db`，**用完刪掉**。今天累積了三個 `.db` 備份
  佔 426 MB 才被發現。
- 相對路徑的 sqlite URL 錨在 `PROJECT_ROOT`，所以在 worktree 裡寫 `sqlite:///./app.db`
  指到的是 **worktree 的**（不存在的）那一個，不是主樹的。要跨樹就一律用絕對路徑。
- **純讀取工具走 `app.db.ReadOnlySessionLocal()`**（sqlite `mode=ro`，不呼叫 `ensure_schema()`），
  不需要複製到 `/tmp` 也不需要手動組 `mode=ro` 的 URI——`app/tools/weekly_report.py` 已改用它；
  上面兩條路徑（手動 `mode=ro` 連線、複製到 `/tmp`）對**會寫入**的工具仍然有效且仍是唯一安全解。

### watcher 掛不上而訊息說「這個槽已經有人在崗」：先看 `$XDG_RUNTIME_DIR` 在不在

**2026-08-12 意外關機之後實際發生,而工具的訊息是假的。** 症狀:

```
mkdir: cannot create directory ‘/run/user/1000’: Permission denied
flock: 9: Bad file descriptor
[decider] 這個槽已經有人在崗，不會靜默降級。
  持有者:                                      ← 空白，那就是它其實不知道
```

**成因**:`/run/user/<uid>` 是 tmpfs,跟著重開機消失,而 systemd-logind 只在**有登入 session**
時重建它。WSL2 起來沒有登入 session 就沒有那個目錄,**而環境變數還在**
——所以「沒設就落回 `/tmp`」那條 fallback 不會觸發（它的判準是「沒設」,不是「不能用」)。

```bash
ls -ld "$XDG_RUNTIME_DIR"                 # 不存在 → 就是這一格
sudo loginctl enable-linger "$(whoami)"   # 永久修，2026-08-12 用的就是這個
```

**不要強制走 `/tmp`**——目錄回來之後會有兩個命名空間,**兩邊都認為自己擁有同一槽**,
**那比沒有 watcher 更糟**。掛不上而原因在人那一層時,用 `.scratch/WATCHER-STANDDOWN.md`
宣告（要有到期時刻與理由)。完整處理與換機器的步驟見 `docs/agents/legacy/2026-08-11-PORTING-pull-era.md` §7.1（已封存）;
**`new_issue.sh` 也會一起壞**（它用 `flock` 配票號)。

### 開新 worktree 後的兩個 symlink（沒做的話 `make verify` 跑不起來）

`Makefile` 用**相對路徑** `.venv/bin/python`，而 worktree 沒有 `.venv` 也沒有 `node_modules`
（兩者都被 gitignore）。開好 worktree 後補這兩條 symlink，一次做完：

```bash
MAIN=/home/tsengwh/20260223-FTP-trainning
cd <worktree>
ln -s $MAIN/.venv .venv
ln -s $MAIN/frontend/node_modules frontend/node_modules
```

- **不要**改用 `npm install` 裝第二份（幾百 MB），也**不要**用 `.worktreeinclude` 複製。
- **不要**只做 `node_modules`：少了 `.venv` 的話 `make verify` 第一步就死在
  `/bin/sh: .venv/bin/python: not found`（2026-08-02 實際踩到）。
- 兩個 symlink 都已被 gitignore（`.gitignore` 的 `.venv` **不能有結尾斜線** ——
  symlink 不是目錄，`.venv/` 匹配不到，會讓它一直顯示為未追蹤）。
- `.venv` 指回主樹**不會**讓測試跑到主樹的程式碼：pytest 的 `importmode=prepend` 會把 cwd 插進
  `sys.path[0]`，蓋掉 editable install。實測 `import app` 解析到 `.worktrees/<name>/app/__init__.py`。
  但這依賴「必須 `cd` 進 worktree 再執行」，見下節。

做完這兩步，worktree 就能跑完整的 `make verify`（前後端 + build + compile），
不需要為了前端測試回主樹。

### 各自有 worktree 之後仍要留意的事（實測踩過）

worktree 解決的是「互相覆蓋檔案」，**不解決「共用同一條 master」**。以下每一項都實際發生過：

- **文字不衝突 ≠ 語意不衝突。** 雙方各自擴充同一個值物件（例如 `PlanningFacts` 加不同欄位），git 會乾淨合併，但行為可能漂移。規則：跑**完整**測試套件，不只跑自己那幾個檔案。
- **重命名共享模組前先確認沒人正在改它。** 一邊把 `zwo_service.py` 改名，另一邊若同時編輯該檔，git 會產生 rename/edit 衝突，比一般衝突難解。規則：`git worktree list` + `git log --oneline -10` 確認該模組不在他人作用範圍內，再改名。
- **不要移除別人的 worktree。** `git worktree remove` 前先 `git worktree list`，只清掉自己那一個。
- **移除自己那一棵之前，先確認沒有背景行程的 cwd 在裡面**（2026-08-11 實測，`session-workflow/issues/70` 的審票者）。
  **背景行程繼承 cwd，而 worktree 會被刪除**：在 worktree 裡掛的長駐行程
  會在那棵樹被移除的當下死掉，訊息是
  `.worktrees/<name>/.venv/bin/python: No such file or directory`。
  **機制沒有壞，是那個行程站在一棵即將消失的樹上。**
  **規則：任何背景行程一律從主樹掛**，不要在 worktree 裡掛。
  P4 之後收件匣已經沒有監聽，**但 `./tools/telegram_watch.sh` 還在**，而它正是這一格的例子。
- **commit 訊息含反引號或括號時用 `-F <file>`，不要用 `-m`。** shell 的命令替換會把 `` `...` `` 整段吃掉，訊息會靜默缺字（實際發生過）。

### worktree 裡怎麼跑測試（重要，有陷阱）

worktree 不會有自己的 `.venv`（被 gitignore）；`frontend/node_modules` 依上一節用 symlink 補上。實測結論：

- **測試 DB 天生就是隔離的，不需要為此協調。** `tests/conftest.py` 在 import `app.db` **之前**就把
  `DATABASE_URL` 覆寫成 `/tmp/ftp-training-pytest/test_app_<pid>_<uuid>.db`，所以每個 pytest 行程都有
  自己的 DB，兩個 session 同時跑測試不會互相污染。
  ——舊版本文件說「兩個 session 都從主樹跑會共用 `app_test.db`」，那是錯的，已於 2026-08-02 更正。
- **但這個保證只涵蓋「會載入 `tests/conftest.py` 的 pytest 執行」。** 把臨時測試檔放在 `tests/` 外面
  （例如 `/tmp` 的 debug probe）時，pytest 的 rootdir 就不是本 repo，`conftest.py` 不會載入，
  `DATABASE_URL` 不會被覆寫，於是落回 `app/config.py` 的預設 —— 寫進 repo 根目錄的 **`app_test.db`**。
  2026-08-02 實際發生：一個放在 `/tmp` 的 probe 在 `app_test.db` 裡建了 plan 與 daily_metric。
  - 這不是災難，`app_test.db` 正是為此存在的安全網，它擋住了寫入 `app.db` 的可能。
  - 但**臨時 probe 一律放進 `tests/`**（例如 `tests/test_zz_probe.py`，用完刪掉），
    才會拿到 `/tmp` 的隔離 DB，也才會測到 worktree 自己的程式碼。
  - `app_test.db` 這個檔案本身可隨時刪除，會自動重建（實測：刪掉後跑一次 `SessionLocal()` 就回來）；
    但**不要移除 `app/config.py` 的 `test_database_url` 預設值**，那是安全網本身。
- **相對的 sqlite 路徑錨在 `PROJECT_ROOT`，不是 cwd。** `_normalize_database_url` 用
  `Path(app/config.py).parent.parent` 展開 `sqlite:///./app_test.db`，所以**你打到哪一棵樹的
  `app_test.db`，取決於 `import app` 解析到哪一棵樹**，跟你 `cd` 到哪裡無關。
  2026-08-02 實例：cwd 在 worktree，但 probe 放在 `/tmp` 使 `import app` 走 editable install
  解析到主樹，於是寫的是**主樹**的 `app_test.db`。判斷方法與上面同一個 ——
  先印 `app.__file__`，它決定的不只是測哪份程式碼，也決定寫哪個 DB。

- **後端可以跑，而且測的是 worktree 的程式碼。** 用主樹的 venv 執行即可：
  ```bash
  cd .worktrees/<task>
  APP_ENV=test /home/tsengwh/20260223-FTP-trainning/.venv/bin/pytest -q
  ```
  原因：主樹的 venv 是 `pip install -e .` 裝的，理論上 `import app` 會指回主樹；但 `pytest` 預設 `importmode=prepend` 會把 rootdir 插進 `sys.path[0]`，蓋掉 editable install，所以解析到的是 worktree。**這個保證依賴兩個條件**：(1) 必須 `cd` 進 worktree 再執行（cwd 決定優先順序）；(2) `tests/` 不能有 `__init__.py`（一旦加了，prepend 的插入點會上移，可能改回主樹）。
- **驗證方法**（不要憑假設，兩棵樹程式碼相同時測試通過並不能證明讀了哪一邊）：
  ```bash
  /path/to/main/.venv/bin/python -c "import app; print(app.__file__)"   # 應含 .worktrees/
  ```
  或在 worktree 放一個只存在該處的標記模組，確認測試看得到。
- **cwd 不保證跨指令留存，這會讓測試靜默測錯一棵樹。** 工具的 shell 可能被重新初始化，cwd 回到主樹。實際發生過（2026-07-31）：一段「量測」跑在主樹上、讀到未修改的 master，結論完全錯誤，而且沒有任何錯誤訊息。規則：
  - 每個指令都自己 `cd` 進 worktree，或全部用絕對路徑，不要依賴上一個指令留下的 cwd。
  - **跑測試前先驗證**再相信結果：
    ```bash
    APP_ENV=test /path/to/main/.venv/bin/python -c "import app; print(app.__file__)"   # 應含 .worktrees/
    ```
  - 用相對路徑改檔特別危險：cwd 若在主樹，就會改到主樹。改完用兩邊的 `git status` 確認落點。
  - **但「我在哪一棵樹」要用 `pwd` 回答，不能用 `git status`**（2026-08-13，`session-workflow/issues/80`
    的實作端）。實際發生：它用相對路徑跑 heredoc 改票檔，而 cwd 早就被前面的 `cd` 留在 worktree 裡；
    它用主樹的 `git status` 乾淨**證明自己寫錯了樹**，於是下了一個 `cp <主樹> <worktree>`
    想「搬回去」——**那個 `cp` 把剛寫好的內容換成了乾淨版。**

    **一棵乾淨的樹讀起來像「我沒有動到它」，而它也可能是「我根本不在這裡」**
    ——`git status` 分不出這兩者，`pwd` 分得出來。
    **這一節原本只教「每個指令都自己 `cd`，或全部用絕對路徑」，而它沒有說怎麼確認你現在在哪裡。**

    **而那個 `cp` 是同一天第三次「用來復原的那一步才是破壞性的那一步」**
    （前兩次是 `git stash` 與 `git checkout --theirs`）——與上面「不要拿還原指令當 undo」
    是同一條，只是這一次的還原指令是 `cp`，而它不在任何清單上。**列舉永遠可能少一個成員。**
- **不要用忙等迴圈等背景任務,而「等 `make verify`」是最常這樣寫的那一格。** 2026-08-13 實測抓到:

  ```bash
  while ! grep -q "MAKE_EXIT" <背景任務的輸出檔>; do :; done     # ← 沒有 sleep
  ```

  **它每一圈 fork 一個 `grep`**,量到 **11% CPU、91 秒燒掉 10 秒 CPU 時間**,
  而**它等的正是需要那些 CPU 的那個 `make verify`**——一個等待者在拖慢它等的東西。
  **判準不是「有沒有 `sleep`」,是「這個等待有沒有在消耗它等的資源」。**

  **正確的做法有兩個,都不必自己寫迴圈**:背景任務結束時 harness 會**主動通知**
  （所以最省的等待是**什麼都不做,去做別的事**);真的要輪詢就用 `Monitor`,
  或至少 `sleep 5` 在迴圈裡。**`do :; done` 是這一族裡唯一沒有理由的寫法。**

  **這一格與「併發 verify 會製造重跑連鎖」（`session-workflow/issues/77`）是同一天同一個 session
  身上量到的**,而那不是巧合:**一個要跑第四遍 verify 的 session 才會急著等它。**

- **殺背景任務不等於殺掉 pytest。** 停掉背景指令（或工具端 timeout）後 pytest 子行程可能還活著，繼續吃 CPU 讓下一輪變慢，也讓 `ps` 難以判讀誰是誰。規則：重跑前先 `ps -eo pid,args | grep "[p]ytest"`，用 `readlink /proc/<pid>/cwd` 與 `ps -o lstart= -p <pid>` 確認**是自己的**再 `kill`，不要誤殺別的 session 的。
  - **而漏掉的不只是 pytest 自己，是測試 spawn 出來的孫行程**（2026-08-13 實測）：
    `ps` 抓到一個 `bash /tmp/pytest-of-tsengwh/pytest-44/…/tools/telegram_watch.sh`
    **活了 25 小時**（`ppid` 已經是 1，pytest 早就死了），每 70 秒對 `api.telegram.org`
    打一次 curl。**它是協定測試那一族的東西**——那些測試會 spawn 子行程，
    而 `grep "[p]ytest"` 看不到它們，因為它們的 args 裡沒有 `pytest` 這個字。
    規則：清理時**照 pytest 的 tmp 目錄找**，不要只照指令名找：
    `ps -eo pid,ppid,lstart,args | grep "[p]ytest-of-$USER"`。
    **判準是「它在不在一棵已經沒有主人的 pytest 樹裡」**，而 25 小時的 `lstart` 就是答案。
- **`npm --prefix <主樹>/frontend run test` 測的是主樹，不是你的 worktree。** 這比 pytest 的 cwd 陷阱更隱蔽，因為 `--prefix` **看起來**就是在指定路徑 —— 它指的是主樹。實際後果（2026-08-02，同一段工作連續踩四次）：在 worktree 新增前端測試檔後從主樹跑，看到「39 例全過」就以為驗過了，其實新檔根本沒被收進去。規則：
  - 建好 symlink 後就從 **worktree 內**跑（`cd <worktree> && npm --prefix frontend run test -- --run`），
    不要從主樹用 `--prefix` 指過去。
  - 驗證方式不是看總數有沒有綠，是**看你新增的那條測試名稱有沒有出現**：
    ```bash
    npm --prefix frontend run test -- --run 2>&1 | grep "<你的測試名稱>"
    ```
  - `npm test` 會跑兩套（`node:test` 的 TAP + vitest）。只看 tail 只會看到 vitest 那半，`node:test` 的失敗會被漏掉 —— 要看 `# fail` 那行。
- **worktree 補上 node_modules symlink 之後，前後端都能在 worktree 裡跑完整驗證**，不再需要「純後端任務才適合 worktree」那條限制。若沒建 symlink，`make verify` 就只有後端那一半有效，回報時必須說明。

- 若已在共用 working tree 中發現他人未提交的變更（`git status` 出現自己沒動過的檔案）：
  - **絕對不要** `git add -A` / `git add .` / `git commit -a`，只用明確路徑 `git add <file>` 暫存自己的檔案。
  - 暫存後用 `git diff --cached --stat` 複核，確認沒有混入他人變更（出現自己沒寫過的刪除行就是警訊）。
  - 不要 `git stash`、`git checkout --` 或還原他人檔案。**這條的範圍比「他人」大**：
    **還原指令不分辨你想丟的與你不想丟的。** 2026-08-09 實際發生：為了量測「舊版行為」
    把 master 版本蓋回一個測試檔，量完用 `git checkout -- <file>` 還原，
    **連同自己還沒 commit 的新測試一起丟掉**（`git status` 事後乾淨，看不出丟過東西）。
    要暫時放一份別的版本進來量測，**就用一個新檔名**（`tests/test_zz_oldprobe.py`，量完 `rm`），
    全程不碰 git —— 不要拿還原指令當 undo。
  - 若自己的測試要寫進他人正在改的測試檔，改開獨立測試檔（例如 `tests/test_<feature>_guards.py`），避免衝突。
  - 跑測試時要分辨故障來源：他人半成品造成的失敗不算自己的迴歸，但必須在回報中誠實說明「因他人未提交變更，`make verify` 無法乾淨執行」，並附上自己影響範圍內的測試結果。

## 時區：活動時間存 UTC，訓練日是本地日（必讀）

`Activity.start_time` 以 **UTC** 儲存，但**一次騎乘屬於騎它的那一天**。台灣是 UTC+8，所以清晨 6 點的騎乘在 UTC 是**前一天 22:00**。

**這不是邊緣案例。** 對真實資料實測（2026-08-01）：最近 200 筆活動有 **46 筆（23%）** 在 UTC 與台灣時間分屬不同日期，而 weekday 分布嚴重扭曲：

| | UTC | 台灣 |
|---|---|---|
| 週五 | 29 | **7** |
| 週六 | 29 | **42** |
| 週日 | 25 | **35** |

實際造成的錯誤：「可用時間漂移」建議會叫使用者把**週五**加進可用日 —— 而他幾乎不騎週五。使用者自己發現的（activity 397 存成 07-24 21:49 UTC，實際是 07-25 週六清晨）。

### 規則

- **任何把活動歸到某一天的地方**，都要用 `training_timezone_service.to_training_day(dt)`，不要用 `dt.date()` 或 `dt.weekday()`。
- **SQL 範圍查詢**用 `training_day_bounds_utc(from_day, to_day_inclusive)` 取 UTC 邊界。
- **兩者要一起用**：SQL 邊界只是縮小列數，每一列仍要用 `to_training_day` 決定歸屬 —— 邊界日的活動兩種算法會不一致。
- 影響範圍不只顯示：週分桶餵給 TiZ 一致性閘門、硬日判定影響品質日間隔、週期邊界改變 Plan Share。**這些都是決策，不是報表。**
- 時區來自 `settings.training_timezone`，不要寫死 `Asia/Taipei`。

### 為什麼會重複發生

`to_training_day` 早就存在、且有 5 個服務在用。但**新寫的程式沒有人提醒就會繞過它** —— 2026-08-01 一次就有四個模組（`plan_fit_service`、`tiz_measurement_service`、`efficacy_attribution_service`、`ramp_test_service`）踩到。寫任何讀 `Activity.start_time` 的程式前，先確認你要的是 UTC 瞬間還是訓練日。

## 模型分派與 Token 節約

**這一節 2026-08-13 重寫,因為它原本只有原則沒有機制,而量到的結果是它從來沒有生效過。**

```
Opus 5   87.9%   cache read 16.0b        ← 五個常駐 session 的 transcript 全是 opus-5
Sonnet 5  4.5%   cache read 821m         ← 而其中一塊是 auto 權限模式的分類器，不是被派去的工作
Haiku 4.5 0.0%   output 13.2k
.claude/settings.json  沒有任何 "model" 鍵
.claude/agents/        2026-08-13 之前不存在 ← 這一格就是「機制」缺的地方
```

### 兩件事是分開的,而混在一起是這一節先前失效的原因

| | 誰決定 | 什麼時候 |
|---|---|---|
| **主迴圈模型** | 啟動時 `claude --model <tier>`，或 session 裡 `/model` | **不是 repo 檔案能設的**（`.claude/settings.json` 的單一值蓋不住角色差異） |
| **subagent 模型** | `.claude/agents/*.md` 的 `model:` frontmatter，或 Agent 工具的 `model` 參數 | 每次派工 |
| **PUSH 執行模型** | `./tools/push_one.sh <票> <階段> --model <tier>` | 每次叫起 |

**所以「重啟 session 就會自己用低階模型」是假的**——重啟只換到你**啟動時指定**的那一個。
本節能保證的只有下面兩列。

### 分派原則（三階,對應三個 agent 定義）

| 工作 | 模型 | 現成的 agent |
|---|---|---|
| 搜尋、檔案探索、「哪裡用到 X」 | `haiku` | **`scout`**（唯讀,沒有 shell） |
| 批次修改、跑測試、格式整理——**決定已經做完,剩下打字** | `haiku` | **`chore`** |
| 規格明確的實作（票有驗收條件、計畫有那一節、Decision 寫明不要做什麼） | `sonnet` | **`build-to-spec`** |
| 困難的架構決策、複雜除錯、**審票** | 高階 | 不派,自己做 |

**審票刻意留在高階,而那有量到的理由**（2026-08-13 一天內三份審票）:
一份找出兩發突變其實沒生效、一份找出斷言量的是「機器上有幾個孤兒」而不是「這次執行留下幾個」、
一份找出 `read_bytes()` 比對分不出「沒有寫」與「寫了一模一樣的」。
**這三件都不是照著票做,是懷疑票**——而那是這套協定唯一的誠實來源。

### 為什麼「派出去」真的省錢,而理由不是 haiku 比較便宜

**成本在 `cache_read`**（Opus 16.0b vs output 43.5m,差三個數量級)。
主迴圈**每一個回合都重讀它累積的整份 context**,所以

> **把一次搜尋派出去,省下的不是那一次呼叫的錢,是它之後每一個回合都不必再讀那些檔案內容。**

實測(裁決端一個 session):1972 個回合、782m cache read,**佔五個 session 總量的 51%**。
**所以「不要把大量檔案內容塞進主 context」是這一節最省的一條,而它靠的是 `scout` 這種唯讀 agent。**

### 裁決端不做實作，因為 PUSH 拿掉了唯一讓它閒著的東西（2026-08-16，使用者發現的）

**使用者的觀察**：「之前用 3 個 PULL 來做反而沒有用這麼快過 我是第三次遇到
在不到一小時 就直接把 5HR 整個用光」。**而 PUSH 的量比 PULL 那天少三倍**：

```
08-15（PULL 尾聲 + PUSH）  57 棒  US$55.69   13:09–13:49 一度七棒同時
08-16（今天）              7 棒   US$23.42   最多三棒
                                             ← 少三倍，卻在一小時內燒完 5HR 額度
```

**所以主因不是 PUSH 的棒數，是裁決端自己的 turn。** 今天 70 分鐘 20 個 commit，
**11 個是裁決端在自己的 context 裡做的**（整個「拆 repo 第 2 步」約 40 次工具呼叫、
4 輪 pytest）。而面板同時寫著 `72% 的用量發生在 >150k context`。

**機制**：

```
PULL 時代   裁決端掛一個**阻塞式** watcher → 在等票回來時根本無法取下一個 turn
PUSH 時代   一棒在背景跑 → 裁決端完全自由，於是它把等待時間填滿自己的 turn
```

**那個阻塞不是為了省錢而設計的，但它就是一道硬的速率限制。**
三個 PULL implementer 各自有自己比較小的 context，而裁決端大部分時間閒著
——**閒著是免費的**。P4 之後它從不閒著，而它的每一個 turn 都付整份 context 的錢。

**規則：裁決端不做實作。** 開票、裁決、審票、路由是它的工作；
批次改檔、跑測試、搬檔案不是。**派不出去的也不要 inline 做**——用 `chore`／`scout`
subagent，或**開一個新 session**，不要在一個 8 小時的 context 裡打字。

**「派不出去」有一個具名的情況，而它今天就是那個加乘**：
`push_one.sh` 的 `REPO` 錨在自己的 `..`，**所以 PUSH 不能跨 repo**。
跨 repo 的工作（例如把協定裝進另一個專案）**必須換 session 做，不是在裁決端做**。

#### 四個對策，依實測效果排序——**只有第二條改得動斜率**

2026-08-16 從轉錄檔量的（`673297ef` 這個 session）：

```
壓縮前最後一個請求  cache_read 402,930 + cache_write  2,115  → 每個請求付 405k
壓縮後第一個請求    cache_read  26,142 + cache_write 59,672  → 每個請求付  86k   ↓79%
今天的爬升          每個請求 +925 token（永久，之後每個請求再付一次）
今天累計付出        79,193,208 token，其中地板 27.9M、**「累積」造成的 51.3M（65%）**
```

| # | 做法 | 量到的效果 |
|---|---|---|
| 1 | **棒改派 `--agent codex`** | 2026-08-15 扛掉 43/55 棒、約 2,060 turn，**完全不進 Claude 帳** |
| 2 | **不要在裁決端讀檔／實作**（用 `scout`／`chore`，它們的檔案內容不進主 context） | 直接壓那個 925 token/請求；今天 65% 的成本在這裡 |
| 3 | **卡在 300k 以上就壓縮** | 405k → 86k |
| 4 | ~~換新 session~~ | **量過之後降級**：相對壓縮只多省約 15k/請求 |

**第 4 條先前被當成大招，而它不是。** 壓縮後的 86k 裡，換 session 也省不掉的是大宗
（`CLAUDE.md` 約 20–27k + system prompt／工具 schema／skill 清單約 25k）；
省得掉的只有壓縮摘要與重讀的票檔。**大招是壓縮，而它把累積歸零、不改斜率**——
用上面的數字算，從 86k 爬回 400k 約需 340 個請求，而今天這個 session 正好跑了 324 個。
**一次壓縮買到的，大約就是這樣的一整天。**

**第 1 條與第 3 條只是把起點推回去，第 2 條才改變爬升速度。**
而地板本身還在長：`CLAUDE.md` 七天 +47%（54,858 → 80,534 bytes，八個取樣點單調上升），
**每一個請求與每一棒各揹一次**——那是 `session-workflow/issues/97`。

### 派工參數：**成本貼著上限就是票太大，那是判準不是感覺**

`--max-budget-usd` 預設 6.00 是煞車。20 棒的歷史裡 **6 棒貼著 $5.5–6.0**
——那些棒不是做完了，是**被錢切斷**（`training-system/issues/07` 的 Resolution
逐字寫著「預算在此耗盡」，然後留下兩個沒做完的問題，於是同一張票派了三棒）。

| 判準 | 動作 |
|---|---|
| 票有明確驗收條件 | **`--model sonnet`**，沒有例外 |
| `total_cost_usd` 貼著上限 | **那張票太大**，下次切小；不要調高預算 |
| 使用者在旁邊看著 | `CLAUDE_PUSH_MAX_CONCURRENT=1` |

**turn 數本身不是浪費**：中位數 44，而那是協定每一棒的地板價
（讀票 + 開樹 + 兩條 symlink + red-green + 一發突變 + 還原 + `make verify` +
commit + `needs_reverify` + `--ff-only` + 路由）。要壓的是儀式，不是模型。

**而 sonnet 每 turn 比較便宜是量到的**：`$0.063`（94 turns / $5.96）
對 `$0.092`（64 turns / $5.89）。今天最貴的兩棒（合計 $9.74，佔一半）
**都走預設模型，而那張票的驗收條件很明確——是派錯了。**

### 要不要派 subagent

**由 agent 自己判斷,不需要每次徵詢使用者。** 本節規範的是「派出去之後用哪一階模型」,
不是「能不能派」。曾經有一條「除非使用者明確要求,不啟動大規模多 agent 編排」被誤讀成後者
（2026-08-02 移除）——大規模編排（Workflow 工具）在 harness 層本來就要求明確 opt-in。

**而 2026-08-13 使用者逐字指示「請修改所有相關設定或文件 讓 MODEL 選擇切換能正常使用 來降低不必要開支」。**
**如果某個 session 收到的 harness 指示是「除非使用者要求不要呼叫 Agent 工具」,那句話就是那個要求**
——它住在 session 設定裡,不在本 repo 的任何檔案裡,所以本檔改不動它,只能在這裡記下授權。

## 教練決策（訓練處方的唯一依據）

- **`COACH.md` 是訓練決策的規則書**，不是參考資料。要輸出任何一週的課表處方時，必須先讀它，並依其 §4 的決策程序逐步執行、依 §7 的格式輸出。
- 流程：`make weekly-report`（量到的事實）→ `COACH.md`（規則）→ `TRAINING_STATE.md`（跨週記憶）→ 處方 → 更新狀態檔。
- **不要憑印象給訓練建議。** 沒讀過這三份就給處方，等於每次重新發揮，行為不一致且無法被審查。
- `COACH.md` 的數字是教練學判斷、可以改，但改動要記進 `docs/COACH-ARCHIVE.md` 的變更表並寫下理由（2026-08-06 從 §10 移出，§10 只留規則與指向）。
- **`docs/COACH-ARCHIVE.md` 不是規則書，下處方時不需要讀。** 它放變更表與外部來源溯源（原 §11a／§11b）；主動防線 §11c（查證過但不成立的說法）刻意留在 `COACH.md`。

## Agent skills

### Issue tracker

Issue 以 markdown 檔存在 repo 的 `.scratch/<feature>/` 下（本 repo 無 GitHub remote，不走 `gh` CLI）。與 `docs/plans/` 分工見文件。See `docs/agents/issue-tracker.md`.

**`session-workflow` 那 98 張票 2026-08-16 搬到 `~/20260816-session-workflow` 了，這裡沒有了。**
本檔與 `docs/agents/`、`tools/*.py` 的 docstring 裡有幾十處寫著
`session-workflow/issues/NN`——**那些號碼逐字不變，只是檔案住在另一個 repo**
（那個 repo 的同名目錄下就是同一批檔案，它自己的兩張讓號到 100／101）。

**協定的票一律開在那邊，不要開在這裡。** 判準是「這張票改的是不是 `tools/` 底下那批協定工具」
——是 → 那邊；是產品（`app/`、`frontend/`、課表、指標）→ 這裡。
`.scratch/QUEUE-archive.md` 也照這條拆過：協定的 91 列搬走，訓練產品的 103 列留下。

### Triage labels

沿用五個預設角色字串（`needs-triage` / `needs-info` / `ready-for-agent` / `ready-for-human` / `wontfix`），在本地 tracker 中以 issue 檔案的 `Status:` 行表示。See `docs/agents/triage-labels.md`.

### Domain docs

單一 context：root `CONTEXT.md`（領域詞彙表）+ `docs/adr/`（架構決策記錄，已建立）。由 `/domain-modeling` 在術語或決策實際被釐清時惰性建立。See `docs/agents/domain.md`.

### 跨 session 決策（實作端提問 → 決策端裁決）

角色第一層的環境變數可用 `SESSION_ROLE`（新）或 `CLAUDE_SESSION_ROLE`（舊）；兩者都設且值不同時，依據會明確列出兩者與各自的值，不會靜默擇一。

**這整套工作流與自行車訓練無關，可以移植**：要帶走什麼、要換掉什麼，見 `docs/agents/README.md`；
裁決端這個角色怎麼運作見 `docs/agents/decider-role.md`。領域規則書（`COACH.md`）不在移植範圍內。

實作端遇到**需要決策而非需要實作**的落差時：在票檔底部 append 問題、**把檔案第 1–2 行改成** `Status: needs-triage` / `Owner: decider`（`Status:`／`Owner:` 只住在檔案最前面那兩行；在內文寫一句不算，機制只讀 header）、commit，然後**繼續做不受影響的部分，不要停等**。決策端 append `## Decision`（**要明寫「不要做什麼」**）、把那兩行改回 `ready-for-agent` / `implementer`、commit。

**關票的永遠是別人**（2026-08-07 起）——做完最後一筆改動的人寫 `Status: needs-review`，不寫 `resolved`；`resolved` 與搬動 `QUEUE.md` 的列由收到的人讀完之後做。**實作端做完交給下一個實作端**（環狀輪替 1→2→3→1，那一槽沒在崗就往下，都沒有才給 `decider`；2026-08-09 起，`session-workflow/issues/27`）；**裁決端自己裁自己改完 → 在崗的實作端槽**。**但 Resolution 裡有「只列不裁」那一節時改寫 `needs-triage` / `Owner: decider`**——需求端的定義非上去不可，同儕審的是程式碼品質。審票的最低動作與那一週的撤回條件見 `docs/agents/cross-session-decisions.md`。理由：一份 Resolution 可以誠實完整、同時包含與 Decision 相牴觸的事實（`issues/24` 做完了而它自己的報告寫著 `measurable: False`），而 `resolved` 會讓那個落差沒有任何機制送回任何人面前。**無條件路由勝過有條件判斷。**

**一張 `resolved` 的票不可以包含待裁決的問題。** 主體做完但有殘留問題時拆成新票，或整張留在 `needs-triage`——2026-08-06 實測：一張 header 已 `resolved` 的票在內文中段留了一個待裁決小節，**機制看不到它**，因為 schema 表達不出「主體完成、一節待決」。傳輸就是 `.scratch/` 的票檔 + commit，`.scratch/` 沒被 gitignore。

**票怎麼送到你手上（P4 之後，2026-08-15）**：**沒有監聽，也不需要。**
票在 git 裡，而回合結束時 `stop_gate.sh` 自己讀 `inbox_scan`——指名給 `decider`
且處於 `needs-triage`／`needs-review`／`needs-close` 的票會**擋住你收尾**；
開場的 brief 也會印一次。冷啟動就從 `.scratch/QUEUE.md` 的「冷啟動接手」段讀。

**這一整段先前教的是「掛阻塞式 watcher、醒來第一件事是重新掛上」，而 P4 把那套刪掉了**
（`push-lifecycle/issues/07`）。**它的教訓換了形式留著**：
2026-08-09 那次 watcher 印出「`issues/03` 已交回」而我只做了重新掛上、沒有讀輸出，
於是在同一則回覆裡寫下一句當場就是假的話——**通知的內容在 stdout，不在 exit code 裡**。
現在對應的是：**閘門擋下你時，擋你的理由裡就寫著是哪一張票，讀它，不要只把它當成一個障礙。**

**`Owner:` 只有兩個合法值**（P4 起）：`decider` 與 `push`，`check_queue.py` 會擋下其他值。
三個 `implementer-N` 槽已隨 watcher 一起刪除。
**不要寫面板名字**——它一重開 session 就失效，而 `inbox_scan` 是精確比對，
於是那張票對任何人**根本不存在**（實際發生過，且沒有任何訊號）。
**已結案票的 `Owner:` 留著當初的槽名沒關係**，`check_queue.py` 跳過 closed，那是稽核軌跡。

**「角色」現在只剩一個有行為的消費者，而它的答案幾乎是常數**（2026-08-15 量的）：

```
roster.py:376              顯示用
session_start_brief.sh:78  顯示用（決定開場印哪一段）
stop_gate.sh:96            **唯一有效果的**：要不要掃 decider 的收件匣
```

`resolve_role` 的三層是 env 宣告 → 面板名字含 decider 標記 → **fallback `decider`**，
所以**「不是 decider」只有一種可能：明確設 `SESSION_ROLE=implementer`**。
**你不需要宣告任何東西**——隨便開一個 session 都收得到票。
**宣告現在唯一的用途是反過來的**：把自己排除在收件匣之外（例如只是在聊訓練、或正在當 PUSH 的編排器）。

### 開第二個 session 就給它 `SESSION_ROLE=implementer`（2026-08-15，一天量到三個實例）

**這條的成因就是上面那三行**：fallback 是 `decider`，所以**兩個乾淨的 session 就是兩個裁決端**，
而**沒有任何東西會說**——槽位在 P4 隨 watcher 一起刪掉了，沒有鎖、沒有持有者。
兩邊的閘門讀同一個 `.scratch/`、同一份 git，同一張票會**同時擋住兩個人**，
而擋人的訊息逐字寫著「裁完再結束」。**它們不是不聽話，它們收到的是同一道指令。**

**碰撞窗口是「有人在寫、還沒 commit」那幾分鐘**，因為 `inbox_scan` 讀的是 commit 過的 header：
先 commit 的那一個一寫進去，另一邊的閘門就看不到那張票了。
**而裁一張票要讀、要驗、要寫，那幾分鐘就是全部的暴露面。**

2026-08-15 一天，同一對 session：

```
① 使用者只請它「開票」，它把票也裁了               architecture/issues/04
   （Codex 的 Stop hook exec 的是同一支 stop_gate.sh，所以它也是 decider）
② 它 commit 的時候洗掉了另一邊 staged 的 revert     git add 過的內容還在，重 add 即可
③ 它結掉兩張沒審完的票                              frontend-ui/02 整份 0 個 `## Review` 段落
                                                    psp/36 的 Review 最後一句寫著「下一步會做 A 和 B」
                                                    而 header 寫 `needs-close`
```

**③ 那兩張的代價是最貴的**：`needs-close` 的意思是「做完、審過、可以關了」，
**而它讀起來與真的審過一模一樣**。同一天 `1c586c3` 就是靠一份同樣薄的驗證進了 master，
讓十一條 golden 紅了半小時，而當時六棒在飛，**每一棒都要為別人的紅燈付一次它自己過不了的 verify**。

**規則**：

```bash
SESSION_ROLE=implementer claude      # 或 codex；要在啟動那一行設，跑起來就改不了
```

它**不影響**那個 session 開票、跑 PUSH、當編排器——PUSH 的每一棒帶著 `CLAUDE_PUSH_TICKET`
marker 走另一道閘門。少掉的只有「回合結束時被指名給 `decider` 的票擋住」。

**不要寫進 `.claude/settings.json` 的 `env`**：那會套到每一個 session，
包括你希望它裁票的那一個。這是「開哪一個 session」的決定，屬於啟動時，不屬於專案設定。

**而這條是紀律，不是機制**——沒有任何東西會擋下第二個裁決端。
要不要加機制先別急：**先問它是不是某個已知不變式的推論**（見下面「開票的節制」），
而這一格的不變式已經寫在上面了。

**而「關票由裁決端做」是協定的約定，不是機制**：`tools/close_ticket.sh` 裡**沒有任何角色檢查**
（它只檢查票的狀態必須先是 `needs-close`）。**任何人打那個指令都會成功。**
先前這一段讀起來像是有守衛，而那句話是假的——**沒有量過就別說「這個只有 X 能做」。**

**PUSH 也不問呼叫者是誰**：`push_one.sh`／`push_driver.py` 沒有任何角色或身分檢查，
`push_stop_gate.sh` 的判準是 `CLAUDE_PUSH_TICKET` 這個 marker 在不在——**它擋的是那一棒，不是叫起它的人**。
所以編排器可以是任何 session（包括 Codex 叫 `--agent claude`），而閘門是用 `--settings` 注入的，
與呼叫者的環境無關。

**而「沒有槽」這件事有一個推論值得寫出來**：`session_role.py` 的 fallback 是 `decider`，
所以**一個沒有命名、沒有設 `SESSION_ROLE` 的 session 也收得到票**。
先前 fallback 是 `implementer`，那在有三個槽的世界裡是對的；
只剩一個位址時，預設指向它才是對的——否則閘門的第一個判斷就不成立，
而**那個失敗是靜默的**（`issues/07` gap 3）。

**裁決端指派前先跑 `./tools/roster.py`，指到「已經有人持有的槽」。** 指到空槽不會壞掉
（票會留在 `QUEUE.md` 等冷啟動撿走，那是機制），但它不會叫醒任何人。
**已結案票的 `Owner:` 留著當初的名字沒關係**——`check_queue.py` 跳過 closed，
而那是「當初誰做的」，屬於稽核軌跡。這與 harness 的 Agent Workflow（ultracode）／Session Subagent 是**不同層級**的東西，可以疊起來用（本協定本身就是一個 **Agent Team**）——**判準是「結果要送到誰手上」**：只送回呼叫者 → subagent 或 `Workflow`；要送到別人、或要活過呼叫者 → 開票。**turn 內查得完的事用 subagent，不要為此開新 session**（入場費）。需要大規模、確定性 fan-out 時 `Workflow` 勝過開三個 session。**「實作端活得久」不是它的優點**，那只是容忍度：讓結論活過壓縮的是票檔與 git，不是 session 壽命。三方比較表見 `docs/agents/cross-session-decisions.md`。

**壓縮打到時，只存在對話裡的結論就消失了**：任何活過這個 turn 的結論，在得出的那一刻就落檔，不是收尾時。See `docs/agents/cross-session-decisions.md`.

### 開票的節制：先問「這是不是某個已知不變式的推論」（2026-08-09，使用者提出）

**量到的事實**：`.scratch/` 四天累積 113 張票，其中 **`session-workflow` 51 張**——
修的是管票的工具，不是產品。而那 51 張裡 **17 張在問同一個問題**
（`01`／`02`／`03`／`18`／`23`／`24`／`25`／`29`／`30`／`31`／`33`／`34`／`36`／`45`／`46`／`50`／`51`：
「這個 session 到底有沒有掛上監聽、誰在崗」）。

**那 17 張大多是同一條不變式的推論，而不變式直到 `issues/46` 才被說出來
——是使用者說的，不是裁決端**：**槽的持有者是 session，不是那個一次性的 watcher 行程。**
不變式一旦寫下來，`34`／`36`／`45`／`50`／`51` 全部是它的推論。
**若它在 `01` 就被命名，後面十幾張多數不必存在。**

**所以開票之前的第一個問題不是「這是不是缺陷」，是「這是不是某個已知不變式的推論」。**
是 → 去補那條不變式的守衛，不要開新票。
不是 → 才問「它有沒有造成過可指名的代價」；沒有 → **寫進文件，不開票**。

**理由是成本，而它有兩個可量測的形狀。** 一張票的固定成本是裁決 + 一個 worktree +
一次 `make verify` + 一次同儕審，**遠大於改動本身**。而使用者為此付 token。

**第二個形狀 2026-08-10 量到，而它落在所有人身上，不只是開票的人**：

```
全套後端            2543 條 / 249.05s
協定測試（30 檔）    281 條 / 177.57s   ← 11% 的測試數，71% 的牆鐘時間
其餘               2262 條 /  71.4s
每條成本            0.63s  vs  0.032s   ← 20 倍
```

**那 30 個檔案就是那 51 張 `session-workflow` 票留下的**，而它們慢不是因為條數，
是因為每一條都在 spawn 子行程並**等一個寫死的超時**（`session-workflow/issues/61`）。
**所以「修管票的工具」的代價不只是 token，是每個人每次合併前多等的那幾分鐘。**
`make verify` 從 33 秒（2026-08-02，1696 條）變成 4 分 09 秒，
而**測試數只增加 50%**——差額幾乎全在那 30 個檔案裡。
**「我發現了一個缺陷」不等於「必須開一張票」。**

**這一節本身就是一個反例警告**：使用者在票數約 20 張時就問過「這是合理的嗎」，
而那之後裁決端又開了 **22 張** workflow 票。**節制不是知道就會做的事，所以它寫在這裡。**

## Commit 與 PR 規範
- Commit 訊息沿用既有前綴：`feat:`、`fix:`、`docs:`、`chore:`，可加 scope（如 `feat(p2): ...`）。
- 每個 commit 只處理一個明確主題，避免混雜改動。
- PR 請附上：
  - 變更摘要與動機
  - 影響檔案/模組
  - 驗證指令與結果
  - 若有 UI 變更，附截圖

## 安全與設定提醒
- 以 `.env.example` 建立 `.env`，敏感資訊不可提交。
- Strava OAuth 金鑰僅供本機/私有環境使用。
- 禁止提交產生物與暫存檔（例如 `app/config/p2_models/`、SQLite journal 檔）。

## Production DB Hard Guard
- `app.db` 視為正式開發資料庫。除正常 API / app 執行流程外，agent 不得在除錯、手動驗證、臨時腳本、REPL、sqlite CLI、heredoc Python 中直接對 `app.db` 做任何寫入或 schema 操作。
- 嚴禁對 `app.db` 執行下列操作：
  - `drop_all`
  - `create_all`（當其效果是重建既有 schema）
  - `Base.metadata.drop_all`
  - `Base.metadata.create_all`
  - 全表 `DELETE`
  - `TRUNCATE`
  - 覆寫、重建、複製回寫、或任何會破壞現有資料的操作
- 測試與除錯若需要操作資料庫，只能使用：
  - pytest 測試資料庫
  - `/tmp` 下的臨時 SQLite 檔
  - 明確命名的副本，例如 `app_debug_copy.db`
- 在執行任何可能寫入資料庫的手動 Python / shell / sqlite 指令前，必須先明確驗證目前連線或目標檔案不是 `app.db`。未驗證前，不得執行。
- 若發現目標是 `app.db`，agent 必須立即停止，不得繼續嘗試，必須改用副本或測試資料庫。
- 若任務涉及 schema、seed、資料回填、debug script、資料修補、migration 驗證，預設一律建立副本資料庫，不得直接使用 `app.db`。
- 若 repo 內存在 `.codex/skills/safe-db-operations/SKILL.md`，凡是資料庫寫入、schema 變更、除錯腳本、手動資料修補相關工作，都必須先遵循該 skill。
- 若已對 `app.db` 執行了未授權寫入或破壞性操作，agent 不得掩蓋、不得繼續操作，必須立即回報並先做現況確認，再等待使用者指示。

### Bash 層從 2026-08-10 起有一個閘門，而**你必須知道它蓋不到什麼**

`tools/kill_guard.py` 掛在 `PreToolUse` / `^Bash$`，會擋下**可解析的寫入形式**：
重導向（`> app.db`、`>> app.db`、`tee`）、`cp`／`install`／`rsync`／`ln` 的**目標端**（**`mv` 刻意不在這一行**——它不是 copy，它的來源端會消失，所以走下面那一行）、
`rm`／`shred`／`truncate`／`unlink`／**`mv`** 的任一操作元、`dd of=`、
`find … -delete` 與 `find … -exec <破壞性命令>`（連言：要同時有破壞性旗標與拼出 `app.db` 的 token，
所以 `find . -name app.db` 本身放行）、
以及 `sqlite3 app.db "<非唯讀語句>"`。**比對的是檔名**，所以絕對路徑與 `.worktrees/x/app.db` 一樣被擋。

**而這裡有一個性質比清單本身重要：移除的拼法是列舉的，不是推導的。**
`rm`、`find … -delete`、`mv`（來源端）各是一次獨立的列舉，
**所以「不在清單上」不等於「安全」**——已知未擋的例子：`rsync --remove-source-files app.db /tmp/`。
**列舉永遠可能少一個成員，而少掉的那個失敗是靜默的**，
這就是為什麼上面那份規則仍然是主要的防線，而閘門只是它前面的一道篩子。

**它蓋不到的三格，名字記在這裡，完整說明在 `tools/kill_guard.py` 的 docstring
（`WHAT THIS GATE CANNOT SEE`）**：

| 蓋不到 | 例子 | 為什麼刻意不做 |
|---|---|---|
| **Python 直接開連線** | `python -c "import sqlite3; sqlite3.connect('app.db')…"` | 要辨認它等於解析 Python。**半對的解析器會把「你要自己負責」變成「閘門管住了」** |
| **只有 shell 展開得出來的目標** | `cp x "$DEST"` | 用猜的去擋，第一個被擋掉的會是 `cp app.db $SCRATCH/copy.db`，而那是本節推薦的做法 |
| **巢狀 shell** | `bash -c "> app.db"` | 要看進引號裡，就會把 `echo 'example: > app.db' > /tmp/notes.md` 一起擋掉——那個誤判真的發生過並被修掉 |

**這三格仍然只由上面那份規則管，而「以為已經擋住」比散文危險**——那是 `two-clients/issues/06`
整張票的第一句話。**本節 2026-08-11 才補上**：在那之前這段話**只存在於
`AGENTS.md`（給 Codex 的那一份）與程式的 docstring 裡**，而 Codex 已經退出，
**於是「Bash 層有閘門」這件事對每一個 Claude session 都是不存在的**。
一份寫在沒有讀者的檔案裡的規則，與沒有寫，是同一件事。
