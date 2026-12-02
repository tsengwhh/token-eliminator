# `docs/agents/` —— 跨 session 工作流

這個目錄寫的是「**多個 AI coding session 怎麼在同一個 repo 上一起工作**」的協定。
**裡面沒有任何一條依賴特定領域**：它管的是票、路由、閘門和驗證順序，不管產品本身。

## 這裡有什麼

| 檔案 | 是什麼 | 投放給消費者 |
|---|---|---|
| [`install.md`](install.md) | 安裝、更新，以及消費者端 session 的入口 | ✅ |
| [`tools.md`](tools.md) | 工具索引 | ✅ |
| [`integration.md`](integration.md) | 整合順序與合併後驗證 | ✅ |
| [`comment-norms.md`](comment-norms.md) | 本庫註解與 docstring 的現行判準，供下游自行選用 | ✅ |
| [`skills/`](skills/) | 各 skill 的 SKILL.md | ✅ |
| [`roles/`](roles/) | 流程型角色契約（`implement.md`、`review.md`、`close.md`、`triage.md`、`decider.md`、`remote.md`）；PUSH 四階段已統一載入，對照見 [dispatch](skills/dispatch/SKILL.md) | ✅ |
| [`checklists/`](checklists/) | 特定票按需引用的精簡檢核清單（不註冊成 Skill，避免增加啟動前綴成本） | ✅ |
| [`core-migration-prompt.md`](core-migration-prompt.md) | 消費者從複製模式遷移到 `.protocol` 掛載的通用提示詞 | ✅ |
| [`issue-tracker.md`](issue-tracker.md) | 票放在哪裡、header 有哪些欄位 | ✅ |
| [`triage-labels.md`](triage-labels.md) | `Status:` 可以填哪些值、各代表什麼 | ✅ |
| [`vocabulary.md`](vocabulary.md) | **白話對照**：`Status:`／`Stage:`／`verdict=`／各個計數器分別是什麼，以及「我做完了該寫什麼」。不新增規則 | ✅ |
| [`protocol-config.md`](protocol-config.md) | `.protocol.json` 有哪些鍵、各由誰讀取 | ✅ |
| `protocol-config.skeleton.json`／`settings-hooks.json` | `install.sh` 直接讀取的兩份檔案 | ✅ |
| [`decider-role.md`](decider-role.md) | 裁決端這個角色怎麼運作 | ✅ |
| [`cross-session-decisions.md`](cross-session-decisions.md) | 跨 session 協定：路由、審票、指派，也就是下一個 session 要怎麼操作（`session-workflow/issues/195` 拆出稽核版之後留下的那一半） | ✅ |
| `architecture.md` | 流程圖、狀態機、一條 PUSH 鏈的時序圖 | ❌ |
| 有日期的量測／決策紀錄與兩份稽核（`cross-session-decisions-audit.md`、`decider-role-audit.md`） | 在 [`../refs/`](../refs/)，整個目錄不投放（`session-workflow/issues/645`）。稽核是每一條裁決的理由、事故經過、被否決的替代方案（`session-workflow/issues/195` 拆出來的稽核那一半） | ❌ |
| ~~`domain.md`~~ | **2026-08-17 已從這棵樹刪除**（`session-workflow/issues/111`）。它整份都是上游產品的領域文件慣例，而那份慣例在上游自己的 repo 裡有會持續更新的版本；留在這裡，等於替另一個產品保存它的領域規則。**上游那份不動**；消費者手上已經投放過的那一份也會留著（`install.sh` 沒有 `--delete`），這是對的：它從此變成消費者自己的檔案 | — |
| `legacy/` | PULL 時代的封存文件，**不要照著操作** | ❌ |

**標 ❌ 不代表次要，而是「消費者操作協定時用不到」**，判準見
`session-workflow/issues/110`。它們留在這個 repo，是因為這裡是它們的產地。

維護 `roles/` 時，角色契約只收權限、引用與路由出口，操作步驟指向對應 skill；
保留「權限與邊界、引用 Skills、引用腳本與規格、路由出口」四段骨架，單檔不超過 50 行，
skill 與工具引用使用 `.protocol/` 路徑。修改後在協定 repo 跑
`.venv/bin/python -m pytest -q tests/test_role_contracts.py`，核對結構與引用存在性。

## 這套東西解決的問題（一句話）

**任何只存在於對話裡的結論，都會在下一次壓縮時消失。**
所以決定寫進票、規則寫進文件、狀態寫進 header、送達靠 hook，
而且**每一條路徑在沒人注意的時候也必須成立**。

## 什麼該做成 hook，什麼不該

**判準只有一句：能用檔案或行程狀態機械判定的，做成 hook；需要判斷品質的，留在文件裡。**

hook 擋得住「沒做到」，擋不住「做得差」。`stop_gate.sh` 能保證收件匣還有票時你結束不了回合，
但它不知道你裁得好不好，因為**它只讀 header**。

### 什麼時候把一條規則升格成 hook

**觸發訊號：這條規則被違反了，而且是人發現的，不是 repo 抓到的。**
這時候該做的不是把規則再寫一遍，因為這代表**它放錯了層**。

升格之前，三個條件都要成立：**機械上判定得了、失敗有界、有正式的出口。**
只要有一個不成立，就留在文件層。**一個擋錯的 hook，代價遠比一條被違反的文件規則高。**

### 每個 hook 都要有三件事

1. **一個能證明「它有沒有跑」的證據。** 少了它，「session 沒反應」可能是「hook 沒跑」，
   也可能是「跑了但輸出被丟掉」，無從分辨，而這兩種的修法完全不同。
2. **有界的失敗。** 讀 stdin 要設 timeout，遇到任何錯誤都 `exit 0`
   （壞掉的 hook 不該擋住 session 啟動）。會 block 的 hook 還要有迴圈上限。
3. **一個正式的出口。** 會擋人的規則，必須有一個合法的寫法表達「這次不適用」，
   而且這個寫法要是**狀態的一部分**，不能只是註解。`stop_gate.sh` 的出口是 `ready-for-human`：
   標籤本身就是出口，不必另外發明旗標。

### hook 的成本不是零

`stop_gate.sh` 每次回合結束要 **0.32–0.36 s**；`session_start_brief.sh` 每次啟動要
0.36 s，**而且它的輸出會進 context**。

**「hook 不佔 context」只對沒有觸發的 hook 成立。** `SessionStart` 的輸出
每次啟動都要付一次，永遠如此，所以那份 brief 刻意壓在十行以內。
要往裡面加東西，先問「這值得每個 session 都讀一遍嗎」。
延遲也一樣：0.3 秒乘上每一個回合，**再多五個 hook 就要重新量**。

### 擋人的 hook 錯了比沒有更糟

`stop_gate.sh` 第一版用「有沒有持有收件匣的鎖」來判斷身分，**方向剛好弄反了**：
在「有東西在等」的那一刻，鎖正好是空的，**閘門就在唯一需要它的時候把自己關掉了**。
那次是錯成 no-op；要是錯往另一個方向，就會**每個回合都擋**。

**所以會 block 的 hook，兩個方向都要各測一次**，不能只測「它會不會擋」。

## 使用者對 session 說的話，蓋過這整份協定

**這是正確的優先順序**，不是缺陷。但它在操作上有一個後果：一句「請待機」會一直留在
那個 session 的 context 裡，所以就算票指派過去、閘門也響了，**它還是停著等你放行**。

**危險在於機制看不到這件事**：裁決端看到「這個 session 還活著，手上也有一張票」，
就會推論「它正在做」。**這個 repo 修過一整類同樣的問題：機制看不到的狀態。**

沒辦法從檔案偵測到對話裡的一句話，所以這條規則只能放在**使用者這一側**：

> **「請待機」會一直黏著，記得放行。** 如果只是想讓它先別亂動，比較好的說法是
> 「先讀 `.scratch/QUEUE.md` 再開工」：這不會讓它停住，而且它本來就該這麼做。

**裁決端的推論規則**：不要從「有票＋還活著」推論「正在做」。
**唯一可靠的進度訊號是票被交回來**，其他都是猜測。

## 通知用的 bot 名字不要放使用者的代號

**bot 的 username 可以被列舉**（有爬蟲專門掃新註冊的 bot），掃到之後，要猜出同名的
個人帳號只差一步。建立 bot 並不會公開擁有者是誰——**是名字本身把這條線索交了出去**，
不是平台洩漏的。

**用一個跟使用者無關的隨機字串。** username 建立後不能改，只能刪掉重建，
**所以這件事只有一次做對的機會。**
