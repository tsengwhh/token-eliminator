# 白話對照：這些字各自是什麼

**這份檔案不新增任何規則**，只是把散在各處的用詞擺在一起對照。
`Status:` 的完整定義在 [`triage-labels.md`](triage-labels.md)（英文），
header 各欄位的說明在 [`issue-tracker.md`](issue-tracker.md)。

## 先分清三種東西，它們常被混在一起

| | 放在哪 | 誰寫 | 白話 |
|---|---|---|---|
| **`Status:` / `Owner:` / `Stage:`** | 票檔第 1–3 行 | 人或棒寫入，進 git | **票現在走到哪** |
| **`verdict=`** | `legs.tsv` 的一列 | `push_one.sh` 自己算 | **一棒 review 做完後的判定** |
| **`Bounces:` / `Hits:`** | 票檔 header | 工具自動累加 | **這張票撞了幾次牆** |

**`escalate` 屬於第二列，不是狀態。** 票上永遠不會出現 `escalate` 這個字。

## `escalate` 是什麼

一棒 `review` 跑完後，`push_one.sh` 會看它把票路由到哪裡，再回填一個值到 `legs.tsv`：

| 票被路由成 | 記成 | 白話 |
|---|---|---|
| `needs-close` | `verdict=pass` | **審過了**，等裁決端關票 |
| `ready-for-agent` | `verdict=bounce` | **退回重做**，`Bounces` +1 |
| `needs-triage` | `verdict=escalate` | **實作沒問題，但票上有一件沒人裁過的事** |
| 其他／棒死了沒路由 | `verdict=unknown` | 讀不到結果 |

**`escalate` 和 `bounce` 的差別在於「誰要動手」**：`bounce` 是要實作端再做一次，
`escalate` 是要裁決端做一個決定。`escalate` 不代表那一棒做壞了。

**為什麼要記這個欄位**：`issues/163` 量到連續 14 棒 review 全部判 `pass`、一次都沒退回，
後來裁決端自己在其中 6 棒找到缺陷。**當時沒有任何欄位記錄審票棒判了什麼**，
所以這個落差只能靠記憶發現。`./.protocol/tools/board.py` 底部會印出 review 判決分佈：通過 pass、退回 bounce、升級 escalate，以及有其他結果時才列的「其他/讀不到」。

## `Status:` 八個值，一句話一個

（`resolved`／`wontfix` 同一列，加上 `draft` 實際共 9 個值）

| 值 | 白話 |
|---|---|
| `draft` | **建了檔、還沒寫內容。** `new_issue.sh` 一律先給這個值。不會叫醒任何人，要手動升格 |
| `needs-triage` | **等一個決定。** 要有人裁 |
| `needs-info` | **等一個還不存在的事實。** 說不出「該由誰回答」：等的是資料或另一張票，不是人 |
| `ready-for-agent` | **寫清楚了，可以派實作。** 驗收條件寫在票上 |
| `needs-review` | **有人改完了，請審這份改動。** 只有這一個意思 |
| `needs-close` | **等裁決端判斷關票。** 來源含審過、L1 實作棒直送，或驗證轉綠的未開工修紅票（見 [整合規則](integration.md#master-紅了只有驗證者報只有裁決端開票)） |
| `ready-for-human` | **要人親自動手。** 這也是收尾閘門的正式出口 |
| `resolved` / `wontfix` | **已經關了。** 一個是做了，一個是不做 |

`draft`、`needs-info`、`ready-for-human` 這三個**不由收件匣叫醒**
（`inbox_scan.NEVER_WAKES`），但它們仍然是**未結**的票，QUEUE.md 裡照樣要有一列。
`needs-info` 另由 `decider_loop.py` 重查，具名前置機制見
[等待票的具名前置重查](issue-tracker.md#等待票的具名前置重查)。

## `Stage:` 你不用選，它是 `Status:` 的函數

```
draft            → open
ready-for-agent  → implement
needs-review     → review
needs-close      → close
needs-triage     → close
ready-for-human  → parked
needs-info       → parked
resolved/wontfix → closed
```

**沒有選擇的空間**：`check_queue.py` 會逐張比對，對不上就紅
（`check_queue.py` 的 `(a4)` 檢查）。所以**改了 `Status:` 就要跟著改 `Stage:`**；
用 `close_ticket.sh` 關票時，它會自己一起改好。

`Status:` 說的是「下一步在誰手上」，`Stage:` 說的是「那一步是什麼」。
兩個欄位並存是刻意的（`session_role.py` 開頭的 docstring）。

## `Owner:` 只有兩個值

`decider`（人或常駐 session）和 `push`（下一棒由鏈接手）。
**不要寫 session 的名字**：收件匣是精確比對，寫了別的值，這張票就等於對所有人都不存在。

## 兩個計數器

| 欄位 | 誰加 | 到幾就停 | 怎麼放行 |
|---|---|---|---|
| `Bounces:` | review 棒退回時 | `≥ 2` 就不再自動續棒（`push_driver.py` 的 `_bounces()`） | 裁決端自己判斷 |
| `Hits:` | 撞牆（預算／牆鐘）時 | 到 `max_leg_hits`（預設 `2`）就 `exit 4` | 改成 `Hits: 0`，或加 `--override-hits` |

**不要刪掉 `Hits:` 那一行**：刪了之後會改讀 append-only 的歷史，算出來的答案還是一樣。
要放行，就把值改成 `0`。

## 開票規格的四個詞

| 詞 | 白話 | 機械定義／在哪裡 |
|---|---|---|
| **一次做對** | 第一棒實作後就審過，票面沒有缺口，也沒弄紅 trunk | 第一棒 implement 後 review `verdict=pass`（`Bounces` 為 0），票面沒有 `規格缺口：` 行，且這張票沒有弄紅 trunk；計算在 `agent_scorecard.py` 的「一次做對」欄，定義只由 `FIRST_PASS_RULES` 決定（#874）。 |
| **規格缺口** | 票面資訊不足，讓實作或審票無法繼續 | 實作／審票因票面不足而 escalate 或退回時，在 Resolution／Review 寫的獨立一行，格式 `規格缺口：<章節>｜<缺了什麼>`；章節只能是 前提查證／Decision／驗收條件／明確不要做的／header（#874）。 |
| **未裁事項** | Decision 裡還沒裁掉的選擇 | Decision 最後一行固定寫 `未裁事項：無`；有未裁事項的票留 `needs-triage`，不得升 `ready-for-agent`（`Template: v2` 票由 `check_queue.py` 強制擋）。 |
| **冷讀** | 用全新 context 找出票面還缺什麼 | L2／L3 票升格前，派一個只拿到票檔路徑的全新 context subagent 回答「開工前你還需要問什麼」；提問與處理記在票內 `## 冷讀`；派法與記錄格式見 [open-ticket](skills/open-ticket/SKILL.md#步驟)。 |

## 「我做完了，該寫什麼」

| 我剛做的事 | 寫 |
|---|---|
| 實作完成 | `needs-review` / `push`（在鏈上時）或 `decider` |
| 實作完成（票頭與估算皆為 L1 且不在 `.protocol/tools/lib/review_policy.py` 例外清單） | `needs-close` / `decider`（Resolution 附 `重現：` 行與紅綠輸出） |
| 審過、沒問題 | `needs-close` / `decider` |
| 審完要退回 | `ready-for-agent` / `push`，`Bounces` +1 |
| 審完發現票上有沒裁的事 | `needs-triage` / `decider` |
| 裁決要求了新工作 | `ready-for-agent`，**不是** `needs-review` |
| 關票 | 用 `./.protocol/tools/close_ticket.sh <票檔>`，不要手改 |

## 角色相關四個概念不要混用

先分清兩條獨立軸線：

- **能力型角色（Capability Role）**：`scout` / `chore` / `build-to-spec`——描述擅長的工作、工具權限與回報紀律，可跨階段重用。
- **流程型角色（Workflow / Stage Role）**：`implement` / `review` / `close` / `triage`、`decider`、`remote`——描述工作流責任、狀態轉移與驗收出口。

流程型角色契約放在 `.protocol/docs/agents/roles/`：`implement.md`、`review.md`、
`close.md`、`triage.md`、`decider.md`、`remote.md`；能力型角色定義放在
`.protocol/.claude/agents/*.md`。

再對照四個欄位／參數，它們各自代表不同的事，彼此不能自動推導：

| 概念 | 寫在哪／誰用 | 常見值 | 白話 |
|---|---|---|---|
| **`SESSION_ROLE`** | 環境變數（互動／守護程式 session） | `decider` / `implementer` / `remote` | **這個常駐／互動 session 的流程型角色** |
| **PUSH stage** | `push_one.sh <票> <stage>` | `implement` / `review` / `close` / `triage` | **這根一次性 PUSH 棒要跑的工作流階段**（流程型角色） |
| **Claude `subagent_type`** | 互動 session 派原生 subagent（`.protocol/.claude/agents/*.md`） | `scout` / `chore` / `build-to-spec` | **省錢降階的能力型 subagent** |
| **CLI `--agent`** | `push_one.sh`／票頭 `Agent:` | `claude` / `codex` / `agy` | **哪一家 CLI vendor 來跑這一棒** |

## 角色權重與 PUSH

implement（實作）、review（審核）、decider（裁決）是三個角色；PUSH 是一次性派工機制。`implement_agent_weights` 是實作正式鍵，`push_agent_weights` 只是相容別名。權重是角色內相對分配，0 停用自動候選，全 0 暫停自動派工；不代表保留額度的硬上限。缺省、沿用與人工當次例外的完整語意見 [角色候選與權重](protocol-config.md#啟動前確認角色候選與權重)。
