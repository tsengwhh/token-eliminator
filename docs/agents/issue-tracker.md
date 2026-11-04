# 票就是檔案

票與規格活在 `.scratch/` 底下，是 markdown 檔案。**沒有伺服器、沒有 daemon、
沒有訊息佇列**——傳輸是 git，狀態是檔案的前三行。

**這套協定不依賴任何 forge**（GitHub／GitLab 都不需要），
所以 `gh`／`glab` 那類流程與它無關，有沒有 remote 也不影響它運作。

## 慣例

- 一個 feature 一個目錄：`.scratch/<feature-slug>/`
- 規格是 `.scratch/<feature-slug>/spec.md`
- 票是一票一檔：`.scratch/<feature-slug>/issues/<NN>-<slug>.md`，從 `01` 編號（slug 只用小寫英數與 `-`，`new_issue.sh` 會擋）
  ——**永遠不要合併成一個 tickets 檔**
- **狀態記在前三行**：`Status:` 在第 1 行、`Owner:` 在第 2 行、`Stage:` 在第 3 行
  （合法值見 [`triage-labels.md`](triage-labels.md)）。
  **其他地方都不算**：工具與冷啟動只讀那幾行，**寫在內文裡的狀態句子是隱形的。**
- 討論往檔案底部 append

## 開票用 `tools/new_issue.sh`

```bash
./tools/new_issue.sh <feature> <slug> [owner]   # 印出它建好的路徑
```

`owner` 是 `decider`（預設）或 `push`——**那兩個就是整個地址空間**。
它只設 `Owner:`，**每一張新票都以 `Status: draft` 建立**，並在 stderr 印出該升成什麼。

### 為什麼要一個路由不到任何人的狀態

票號是**靠檔案存在**變成原子的，所以建檔不能等到內文寫完。
**在那兩個時刻之間，票是看得見、路由得到、而讀到它的人什麼都做不了**：
沒有東西可以裁，而改 header 會跟正在打字的人撞車。

**升格是手動的**：`check_queue.py` 會對每一張 `draft` 抱怨並持續要求它的 QUEUE 列，
所以忘記的代價是「沒有人被叫醒」，不是「沒有人找得到」。

### `Priority:` 不是排名，而名字是它唯一的問題

每張票放在那裡的其實是**一句「為什麼這值得做」**——對一個冷啟動的實作端，
那是檔案裡第一句有用的話。**`tools/` 底下沒有任何東西讀這個欄位**；
工作順序住在 `.scratch/QUEUE.md` 那張手寫的表。

**這個欄位不會被改名**：改名要動每一張票，去修一個「一句話就能修好的期待」。

### `Touches:` 是可選欄位，`push_one.sh` 用它擋住會撞檔案的並行

票頭（第 4 行起、第一個空行之前）可以寫 `Touches: app/a.py, tests/`——逗號分隔的路徑或 glob（`fnmatch` 語意）。
新派（非續棒）時，`push_one.sh` 拿它跟每一張有棒在飛的**別張**票的 `Touches:` 比：
兩條相等、互相 `fnmatch`、或一條是另一條的目錄前綴就算重疊，**退出碼 6**；`--override-touches` 明說硬派。
**兩邊都有宣告才比**，沒寫的票不擋也不被擋；續棒不擋；`check_queue.py` 不檢查它。
退出碼分工：2 同票同階段已在跑、3 併發上限、4 撞牆停損、5 缺前提查證、6 Touches 重疊。

### `Model:` 是可選欄位，只決定 implement 那一棒的模型

票頭寫 `Model: claude-haiku-5-5`（**只接受 `claude-` 開頭的完整名稱，別名一律 die**——別名會隨 CLI 版本漂移，`session-workflow/issues/238`）時，
**只有 implement 棒**用它；review／close 照各自的預設（opus）。命令列的 `--model` 仍然優先，而它會同時套用到所有階段並帶進鏈。
**要試某個模型做實作、又要保留獨立審核時，用這個欄位，不要用 `--model`**（`session-workflow/issues/236`）。
命令列 `--model` 仍接受別名（當場打字、當場看得到結果）。`legs.tsv` 的 `finished` 列有 `model_actual=`（取自該棒 JSON 的 `modelUsage` 鍵，codex 棒為空），
要求值與實際值對不上、或要求的是別名時，棒結束會在 stderr 印 `[push] 要求 model=…，實際跑的是 …`。

**codex 棒**（`session-workflow/issues/260`）：`--agent codex --model <codex 的模型名>` 轉成 `codex exec -m`，`--effort low|medium|high|xhigh` 轉成 `-c model_reasoning_effort=…`（`--effort` 只給 codex，claude 加它會 die；codex 給 claude 的模型名也會 die）。
**沒指定就不帶旗標，由 `~/.codex/config.toml` 決定**；`legs.tsv` 的 `model=` 只記明確給的 `--model`，沒給就空白（不解析 config 回填）。票頭 `Model:` 仍只收 `claude-*`。

### 為什麼這麼小的事需要一支工具

票號曾經是「`ls` 出最大的加一」，而**四個並行 session 一天撞了五次**。
**碰撞本身是大聲的**（`check_queue.py` 會報重號），**但修復是靜默的**：
重新編號會讓別的票裡的交叉引用指到別人的票，
**而一段引用錯號的 `## Decision` 讀起來跟引用對號的一模一樣。**
那才是這支工具買掉的成本，不是那個重號。

**三種 race，而它需要三個都處理：**

| race | 處理 |
|---|---|
| 同一棵樹、同一刻 | `flock`——掃描與建檔是同一個臨界區（`flock` 的測試與取得是單一 syscall） |
| 不同樹、已經 commit | 也掃 `git log --all`（worktree 共用 `.git/objects` 與 refs） |
| 不同樹、都還沒 commit | 鎖的鍵是 `git rev-parse --git-common-dir` ＋ feature，**所以每棵樹取同一把鎖**；掃描同時列舉 `git worktree list` |

**最後那一種需要兩半同時成立**：實測過只有共用鎖而沒有列舉時，
兩棵樹完美地序列化，**然後兩邊都拿了 02/03/04。**

號碼會跳，**那是對的**——它要的是唯一且單調，不是連續。

**還有一個窗口刻意留著**：另一棵樹建好但還沒 commit 的票。
`check_queue.py` 會對這件事警告，而它的重號檢查接住其餘的。
**三層大聲的檢查勝過第四個機制。**

**它不是強制的，而那是刻意的。** 手寫檔案仍然有效——那本來就防不住
（agent 直接 `Write` 一個檔案就成了），而**假裝防得住會讓下一個人相信一個不存在的保證**。
`check_queue.py` 的重號檢查才是安全網；這支工具只移除了那個造成過每一次碰撞的 race。

### `Level:`／`Risk:` 是可選欄位，只給計分卡分組用

票頭可以寫 `Level: L0..L4`（任務等級）與 `Risk: R0..R3`（風險），定義如下。

| Level | 工作類型 |
|---|---|
| `L0` | 閱讀、蒐集、分類、說明；唯讀，不改程式 |
| `L1` | 小範圍、需求明確、易驗證（單一函式、小 Bug、單元測試、既定規格的小工具） |
| `L2` | 單一模組的實作與局部重構（有限跨檔案修改） |
| `L3` | 多模組、非同步或複雜狀態管理（跨模組重構、併發控制） |
| `L4` | 系統架構與高影響變更；只做規劃／拆解／審查，不自動合併 |

| Risk | 工作類型 |
|---|---|
| `R0` | 純讀取、無副作用（文件整理、程式閱讀） |
| `R1` | 小型且可逆的局部修改（測試、工具腳本） |
| `R2` | 可能影響使用者流程或多模組（API 契約、背景任務） |
| `R3` | 資料遺失、安全或服務中斷風險；一律人類核准，不自動合併 |

`Level` 描述複雜度與自主修改範圍，**不等於風險**：20 行的改動可以是 `L1` 而 `R3`。
**都是選填，舊票不補**；沒寫 `Level:` 的票在 `./tools/agent_scorecard.py` 歸到 `L?`。
`Level: L0`／`L1` 另外決定 implement 棒的預設模型（`issues/290`）；`Risk:` 目前沒有任何工具讀它。
`agent_scorecard.py` 唯讀：依 `(agent, model, Level)` 印票數、一次過、弄紅 trunk、越界、成本與牆鐘中位數，少於 5 張標「（樣本不足）」（`issues/287`）。
