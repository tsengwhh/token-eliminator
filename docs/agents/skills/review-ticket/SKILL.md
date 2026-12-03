---
name: review-ticket
description: '審票——審一張 needs-review 的票（自己審或當審票棒）：重新量、決定放行／退回／升級、寫 Review 段與 Rule: 行。'
---

# 審票

**完成的判準：Review 段有你自己重跑的實際輸出（不是讀報告），每一發突變一行 `重現：`，結論是放行、退回或升級三者之一，票頭已照結論路由。**

## 最低動作：重新量，不是讀一遍

照 `.protocol/docs/agents/cross-session-decisions.md`〈② 審票的最低動作：重新量，不是讀一遍〉：自己跑覆蓋測試、自己重算報告裡的數字、自己重跑突變（skill `reverse-mutation`）。
同時必做兩項**覆蓋測試以外的盲點檢查**，並把實際查核輸出／結論寫進 Review（避免只照覆蓋測試打勾就放行）：
1. **漏網呼叫端檢查**：對本票改動的函式、介面或設定鍵，至少 grep 一次 repo 內所有呼叫端，核對有沒有平行路徑或漏改分支（例如改了 `dispatch_ready()` 卻漏掉 `run_one()`，`issues/592`）；抓到漏改歸第 1 種退回理由（沒做到票要求的事）。
2. **真實型別契約檢查**：核對新增測試是否實例化既有資料結構的正式型別（dataclass／NamedTuple）：若測試用 `SimpleNamespace`／`dict` 假冒既有型別而可能掩蓋欄位契約錯誤，歸入第 2 種退回理由（守衛擋不住該擋的東西，`issues/617`、`620`）。
實作棒若解過整合衝突，依 [integration.md](../../integration.md)〈`exit 11` 衝突自解與止損〉，對照 `## Resolution` 的衝突檔與採用原則複查 merge commit，確認雙方改動語意均保留；發現問題仍依下方三種退回判準路由。
要人為製造負載重現 flake 時，照 skill [`dispatch`](../dispatch/SKILL.md)〈壓力重現的負載上限〉：worker 加人造負載 ≤ `$(nproc)`、`timeout` ≤ 600 秒。
**「覆蓋測試」＝票的驗收條件列的測試檔**，不含相關測試清單：相關測試由實作棒的 `integrate.sh` 整合時已跑過（綠才能合進 master），審票棒**不重跑**，改在 Review 引用實作棒 `## Resolution` 裡貼的那一行 `相關測試：N 個檔，M 秒`（或超限時的「先跑前 N 個高優先檔，其餘 M 個延後」、「沒有需要加跑的相關測試」）。找不到那行就寫「沒找到整合的相關測試紀錄」列進「只列不擋」，**不因此自己補跑**。
有 `延後：` 清單、且其中有與本票改動直接相依、覆蓋測試沒跑過的檔時，可從 `延後：` 清單挑**最多 5 個檔**補跑，把指令與結果寫進 Review；嚴格上限 5 檔，不跑全套（其餘仍交給 `trunk_verify.sh`）。
每一發突變寫一行 `重現：./.protocol/tools/mutate.sh …`（**不要包反引號**，`close_reproduced.py` 會照這行重跑），下面貼紅綠輸出。**沒被殺的突變不要用 `重現：` 前綴**（改寫 `未殺：`）——關票會重跑每一行 `重現：`，全被殺才關（issues/410）。
這一行用 `shlex.split` 解析、**不經 shell**：不能用 `$(…)`、變數或多行字串；多行突變改挑一段單行、只命中一次的子字串（issues/342 的第 4 發因此重現失敗）。
審票棒交接 `needs-close` 時，收尾閘門會執行 `./.protocol/tools/close_reproduced.py --check <票檔>`，檢查 **master 已提交版本**的最後一個 Review；被拒絕就依原因改好、重新 commit（最多擋 3 次，第 4 次放行交關票端處理）。
也可用同一指令自查：它只解析、不跑突變、不寫檔，工作樹不必乾淨；通過 exit 0，拒絕 exit 1。

**量完一項就先落盤**（審票棒可能在任何一步被預算收掉，結論只存在 context 裡等於沒做）：每量完一項（覆蓋測試、每一發突變）就把實際輸出附到票末的 `## 進行中（Review，<run id>）` 小節（標題不用 `## Review（…）`，`close_reproduced.py` 會把它當成最後一個 Review），並在自己的 branch 上 commit——秒級，不必整合。
接手的審票棒讀到前一棒的「進行中」小節時：**被審的實作 commit 沒變**（記下的 SHA 等於現在的）就沿用那幾項、在 Review 註明「沿用 <run id> 的量測」，只補沒量完的；SHA 變了就全部重量。
最後的 Review 段取代「進行中」小節，同一張票只留一個 Review 結論。

## 退回（bounce）的判準是列舉的，其餘一律「只列不擋」

**退回只有三種理由：**

1. 改動沒做到票要求的事。
2. 它新加的守衛擋不住它該擋的東西（突變沒被殺）。
3. 它弄壞了既有的東西。

**等價差異**（實作寫法與 Decision 不同，但目的相同、驗收與突變都綠）走放行，不升級 `ready-for-human`；裁決端依 `decide` 記下接受理由。

**其餘一律寫進 Review 的「只列不擋」一節，然後照結論路由**——散文、命名、判準比需要的寬但那件事已經有覆蓋、票沒有要求的檔案裡的發現。
**`Bounces` 到 `1` 之後，只有第 1 種可以再退回。**
「只列不擋」不是放水：那一節仍然要貼實際輸出，而它會變成下一張票的驗收條件。

**新守衛只擋列舉的寫法、票上也沒有以性質為界的兜底**（skill `open-ticket` 步驟 4）：這是票規格的缺口，不是實作沒做到，**不退回**；
寫進「只列不擋」，點名該由哪個上限（時間、成本、負載）兜底，交裁決端決定要不要開票。

**審票時發現值得機械化把關的通病或不變式**：不拿尚未存在的新規則退回眼前這張票；照 skill [`propose-lint-rule`](../propose-lint-rule/SKILL.md) 過門檻並把提案寫進「只列不擋」（裁決端／互動 session 自己審時可直接開票或更新審查清單）。

## `Rule:` 行

退回或升級時，Review 段多加一行 `Rule: <CLAUDE.md 或 .protocol/docs/agents/skills/*/SKILL.md 的標題逐字>`（`issues/214`、`324`）；沒有任何一節涵蓋就寫 `Rule: none`——那本身是「規則書有缺口」的訊號。`./.protocol/tools/rule_anchor_scan.py` 會列出沒寫或指錯的票。

## 路由

照 `.protocol/docs/agents/cross-session-decisions.md`〈③ 分流：Resolution 裡有沒有「只列不裁」〉：

- 通過 → `needs-close / decider / close`。
- 退回 → `Bounces` +1，回 implement。
- 有沒人裁過的事 → `needs-triage / decider`。
