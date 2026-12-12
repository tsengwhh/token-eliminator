---
name: open-ticket
description: 開票——把一件要做的事寫成實作端不必問就能做完的票（前提查證、Decision、突變驗收、明確不要做的）。裁決端要開新票、把一個發現拆成票，或使用者說「回報上游GITHUB」時用。
---

# 開票

**完成的判準：實作端只讀這張票的六塊——header、`## 問題`、`## 前提查證`、`## Decision`、`## 驗收條件`、`## 明確不要做的`——不必問任何人就能做完，而且做完會被突變驗收擋住或放行；`Level: L2`／`L3` 另須完成下方冷讀步驟並記錄於 `## 冷讀`，其餘章節選填。**
走「回報上游GITHUB」分支時，完成的判準改為 GitHub issue 建立成功，並已把 URL 回報給使用者。

## 先問要不要開

照 CLAUDE.md〈開票的節制〉：這是不是某個已知不變式的推論？是 → 去補那條不變式的守衛；
不是 → 它有沒有造成過可指名的代價？沒有 → 寫進文件，不開票。能一張收多項就不要開多張。

## 回報上游GITHUB

**觸發：使用者說「回報上游GITHUB」。** 沒有這個關鍵字就走下面原本的本機開票步驟。

1. 照上面的「先問要不要開」判準確認回報有可指名的代價。
2. 在 session 的暫存目錄寫草稿：第 1 行 `Slug: <slug>`（`^[a-z0-9]+(-[a-z0-9]+)*$`）、第 2 行空行，之後是 Markdown 內文。
   草稿必須有 `## 問題`（寫法同下方本機開票步驟 3）與 `## 前提查證`（寫消費者那邊親手看到的事實，標明 `python3 .protocol/tools/internal/protocol_core.py lock-read .` 第 1 行的協定版本）；有修法想法另寫在選填的 `## 建議`，不要混進 `## 問題`。不必寫 Decision，收件端會落 `needs-triage` 交裁決端裁。
   草稿不寫進任何 `.scratch/`，也不跑 `new_issue.sh`。
3. 在消費者 repo 跑 `./.protocol/tools/report_upstream.sh <草稿檔>`，把成功印出的 issue URL 回報給使用者。
   exit 2 表示草稿或上游設定檢查失敗，尚未呼叫 `gh`；exit 3 表示回報失敗，錯誤會附草稿路徑。
   fine-grained PAT 缺 `Contents: Read-only` 時，錯誤會出現 `defaultBranchRef`。
   失敗時保留草稿，依錯誤修好後重跑；`gh` 認證用 `gh auth login`，不自動重試或排隊。

## 關票共用阻塞

**觸發：收到 `blocker-` 事件。** 先用事件的阻塞名核對 master 上同名未結 `Blocker:` 票；已有就沿用，沒有才照下方步驟開一張修復票。
根據事件附的第一次失敗 stdout／stderr 查證根因，裁定修法與驗收；本回合完成開票並提交，實作交給 PUSH。
票頭前 15 行內填 `Blocker: <阻塞名>`、`Origin: <本事件檔名>`，路由 `ready-for-agent / push`。
`land.sh` 對同名未結票拒絕落地（exit 8）時，沿用既有票；解凍機制見 [整合規則](../../integration.md#關票共用阻塞)。

## 切票：開幾張、切線畫在哪

開票當下就決定開一張或幾張，不等 L4／棒數／成本才拆（那些仍是事後補救）。

- **垂直切片**：一張票落地後，單獨能用一發反向突變證明一個操作者看得到的行為。只改格式、只加欄位、只搬程式碼而沒有呼叫端用到的，是水平切，要沿行為重切。
- **不為降 Level 而切**：已是單一垂直切片的票，估 L3 也維持一張；一張票含兩個以上可分開證明的行為才切。
- **可合併**：同一模組＋同一測試檔的小行為合在一張，各自有驗收，突變一發打在風險最高的判斷；跨模組的分開。
- **前置重構**併進第一刀；本身已 ≥ L2 才單獨開。
- **唯一水平例外**：大範圍機械改動走 expand–contract，標題尾寫 `（expand–contract：expand）`／`（… migrate n/N）`／`（… contract）`。
- **一次開多張**：各自獨立、用 `After:`（可逗號列多個）串，不設母票與總驗收；每張的前提查證與 Decision 完整寫在自己票裡，不寫「見 #N」。母票＋總驗收只用在拆既有的票（下一節）。

## 拆票時

依 [issue-tracker 的拆票契約](../../issue-tracker.md#拆票子票標題與母子關聯) 建立子票標題、`Parent:`、母票 Decision 與恢復條件表；以其中全部必填項作拆票完成判準。切線同樣照〈切票〉的垂直切片判準。母票停放時在 header 填 `Recheck-After:` 列齊全部等待子票，
格式與重查條件見 [等待票的具名前置重查](../../issue-tracker.md#等待票的具名前置重查)。關票承接入口也在拆票契約，停放時就要指定。

## 步驟

1. `./.protocol/tools/new_issue.sh <feature> <slug> [decider|push]` 配號建檔（原子的）。
   - 要派 PUSH 棒、或不是這個 turn 當場做 → `push`；這個 turn 當場派 subagent 做完（CLAUDE.md〈規格完整的票走快車道〉）→ `decider`。
   - 若工具以 release clone 訊息拒絕（exit 2），回到消費者 repo 操作；要送 GitHub 仍須使用者說「回報上游GITHUB」，再走上面的分支。
2. header（第 1–2 行機器讀）：`Status: ready-for-agent`、`Owner:`；接著 `Priority:`（開頭寫 `高`／`中`／`低`，driver 的完整排序見 [dispatch](../dispatch/SKILL.md#push-棒push_onesh)；其後最多一句短語，完整「為什麼值得做」寫在 `## 問題`）、`After:`（依賴的票號；那張落地之前 driver 不派這張。Touches 只擋在飛的票，擋不住兩棒之間的）、`Touches:`、`Agent:`（使用者有指定才寫，作各階段角色池內的固定偏好；空著依當前角色政策選派，見 [dispatch](../dispatch/SKILL.md#派工參數)）、`Level:`（**必填**，定義只看 [issue-tracker 的 Level 表](../../issue-tracker.md)；`L4`（應拆解）不得直接 `ready-for-agent`；開票後跑 `ticket_preflight.py`，它會印唯讀的估算等級，與票頭不符或估算 L4 時先考慮拆票；不可留空或寫中文「小／中」，避免成本報表落入 `L?`）、`Risk:`。
3. **問題**：以行首 `## 問題` 作標題，2–5 句白話寫發生什麼事、誰會撞到、不修的代價、做完要達到什麼；不寫檔名與行號。
4. **前提查證**：以行首 `## 前提查證` 作標題（後面可加日期），寫你親手查過的事實——檔名與行號、現在的行為、實際輸出。實作端不會再查一次，這裡錯了整張票錯。凡 Decision 會引用既有 class 欄位（如 dataclass／NamedTuple）或函式簽名時，必須先讀定義行並寫明實際欄位名，不得憑印象填寫（`issues/617`、`620`）。
   `check_queue.py` 對 `ready-for-agent / push` 與 `push_one.sh implement` 共用 `.protocol/tools/premise_gate.py` 的標題判準；其他標題如「獨立查證」不算。`check_queue.py` 對所有 `ready-for-agent` 的 `Template: v2` 票檢查五個內文章節（問題、前提查證、Decision、驗收條件、明確不要做的）存在且非空、Decision 末行 `未裁事項：無`、明確不要做的不是單獨的「無」，以及 L2／L3 的 `## 冷讀` 非空；只擋形式，不評內容。
5. **Decision**：每一個設計選擇都在這裡裁掉。實作端還要選的東西，就是會變成 `escalate` 的東西。
   **票要加守衛時，先回答：它擋的是性質，還是寫法？** 性質是有上限的量（時間、成本、負載、資源）；寫法是列舉出來的幾種指令或字串。
   只擋寫法的守衛，Decision 裡要另外有一個以性質為界的兜底，或者寫明為什麼不需要——下一種沒列到的寫法照樣會過。
   **Decision 改動既有函式簽名、預設行為或一類呼叫端時**：在 `## 前提查證` 附上列出 repo 內全部呼叫端的 grep 結果（範圍含 `tests`：monkeypatch 與 mock 的替身也是呼叫端）（避免遺漏平行路徑，例如 `dispatch_ready()` 與 `run_one()`，`issues/592`），並在 Decision 寫出**不變式**與該條 grep，預設授權「同一不變式的漏網呼叫端照同一規則改，列進 Resolution」，不必只列不裁；只有改法與 Decision 不同時才只列不裁。
   **Decision 推翻一條既有不變式時**（某個欄位不再決定結果、某種輸入從拒絕改成接受…）：Decision 另寫預設授權「既有測試的期望值若依賴被本票推翻的不變式，准改期望值、不改測試意圖，逐條列進 Resolution」；並在 `## 前提查證` 附上對 `tests/` 搜**性質**（凡讀寫該欄位或依賴該行號的地方，不只一種寫法）的 grep 結果，把命中的測試檔全部列進覆蓋測試與 `Touches:`——合併前的相關測試只跑前 N 檔、PUSH 棒也不跑全套，漏列的測試會分批撞到、一次退回一部分（`issues/909` 退回兩次、`issues/912` 修 trunk 紅）。不要求實作棒跑全套：全套由背景驗證者在整合後跑（`issues/912` 裁決）。
   - 實作端必須遵守的規則，不論出自 CLAUDE.md、skill 或角色契約，都要把**規則本文**寫進票內；連結只作出處，不能只放連結。
   - 末行固定寫 `未裁事項：無`（有未裁事項的票留 `needs-triage`，不得升 `ready-for-agent`）。
6. **驗收條件**：
   - 每一條驗收（a、b、c…）都要對應具體測試 nodeid（`tests/檔.py::函式`）或可執行指令＋期望輸出；不接受「行為正確」「符合預期」「正常運作」這類敘述。純文件票用可執行的檢查指令，例如 `grep -c '<字串>' <檔>` 期望 `1`。測試既有資料型別（dataclass／NamedTuple）時，必須實例化正式型別，禁止用 `SimpleNamespace`／`dict` 假冒真實型別，避免欄位錯誤被假物件掩蓋（`issues/617`、`620`）。
   - **反向突變**：**一票一發**——打在本票新增的判斷上，`--expect-red` 指名單一 nodeid、`-n 0`；寫改什麼、哪一條會紅（見 skill `reverse-mutation`）。有審票棒時由審票重現、關票不重跑；L1 直送關票則由關票端於隔離樹重跑 Resolution 的突變。純文件可以不要突變，但要寫明。這種票在票頭加 `Mutation: none`（只有裁決端可寫；push 棒新增會被 push_stop_gate 擋），審票段改寫 `重現：不適用 — <理由>`。
   - **效能／成本優化票**（結論是「變快了」「變便宜了」）：在驗收條件點名實作端與審票端逐項過 `.protocol/docs/agents/checklists/benchmark-checklist.md`；它不是 skill，不點名就沒有人會讀。
   - **`Level: L2`／`L3` 或高風險的票**：同樣在驗收條件點名實作端自檢、審票端對照 `.protocol/docs/agents/checklists/l2-l3-quality-checklist.md`；清單裡的精簡／結構建議只能進「只列不擋」，不是新的退回理由。
   - 覆蓋測試檔：只列**這張票自己的**測試檔（與突變）。相關測試不寫進驗收、不要求棒手跑：`integrate.sh` 整合時依同一來源（`related_tests`，即 `ticket_preflight.py` 列的那份）自動跑，印出 `相關測試：N 個檔，M 秒`；實作棒把那一行（或「先跑前 N 個高優先檔，其餘 M 個延後」連同逐行的 `延後：<檔名>`、或沒有需要加跑的那行）貼進 `## Resolution`（審票棒引用它，見 skill `review-ticket`）。只有消費者把 `premerge_related_tests` 設成 `false` 時，才在驗收列出要手跑的相關測試。
7. **前端視覺的票**：版面或元素開始複雜時，先照 skill `svg-mockup` 畫設計稿、給使用者確認，把路徑寫進 Decision。
8. **明確不要做的**：實作端會順手做的事，具名寫出來。沒有可越界範圍時寫「無：<理由>」，不可只寫「無」。沒有這一節就還不是 `ready-for-agent`。
9. `./.protocol/tools/ticket_preflight.py <票檔>`：照它列的守衛（usage 字串、tools.md、MANIFEST、+x）補進 Decision；它警告相關測試超過合併前上限（只跑前 N 檔）時，拆票或在驗收點名關鍵測試；「文件漂移提示」有命中時，把它列的 `architecture.md` 章節同步寫進 Decision 與 `Touches:`（改的是拓樸就照 skill `arch-diagram`）。〈行數餘裕〉有警告時，Decision 寫明新程式落在哪個檔（不可放寬棘輪）；〈會受介面改動影響的測試替身〉有列出且 Decision 改了介面時，逐檔寫明「准改替身、不改斷言」或「不准改」。
10. **冷讀（`Level: L2`／`L3` 必做，L1 免）**：
    - 派法：`Agent({subagent_type: 'general-purpose', model: 'sonnet', prompt: <下列提示詞，路徑換成票檔絕對路徑>})`，不帶任何其他說明。Sonnet 就是 build-to-spec 實際接手的模型。
    - 提示詞：`你是接手這張票的實作端。只讀這個檔案：<票檔絕對路徑>；不要讀對話紀錄，也沒有人會回答你。列出開工前你還需要問的每一個問題，每題一行，開頭標明卡在哪一節（前提查證／Decision／驗收條件／明確不要做的／header）；沒有就只回「無」。最後另起一行，二選一作答：`可證明：<這張票落地後單獨用一發反向突變能證明的行為>` 或 `水平切：<為什麼證明不了>`。不要開始實作，不要改任何檔案。`
    - 記錄：票內 `## 冷讀` 寫「日期、模型」，然後每一題一行「問題 → 處理（改了哪一節／為什麼不改）」；沒有提問寫「無提問」；另一行記它的「可證明／水平切」回答。有提問、或回答是「水平切」，就先改票（重切）再升 `ready-for-agent`。
11. 提交：`.venv/bin/python .protocol/tools/check_queue.py && git add <票> && git commit ...`（用 `&&`，不要 `;`）。
