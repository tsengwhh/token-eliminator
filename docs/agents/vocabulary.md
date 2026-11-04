# 白話對照：這些字各自是什麼

**這份檔案不新增任何規則**，只把散在別處的字擺在一起。
`Status:` 的完整定義在 [`triage-labels.md`](triage-labels.md)（英文），
header 的欄位在 [`issue-tracker.md`](issue-tracker.md)。

## 先分清三種東西，它們常被混在一起

| | 住在哪 | 誰寫 | 白話 |
|---|---|---|---|
| **`Status:` / `Owner:` / `Stage:`** | 票檔第 1–3 行 | 人或棒，寫進 git | **票現在在哪** |
| **`verdict=`** | `legs.tsv` 的一列 | `push_one.sh` 自己算 | **一棒 review 做完後判了什麼** |
| **`Bounces:` / `Hits:`** | 票檔 header | 工具累加 | **這張票撞了幾次牆** |

**`escalate` 屬於第二列，它不是狀態。** 你在票上永遠找不到 `escalate` 這個字。

## `escalate` 是什麼

一棒 `review` 跑完之後，`push_one.sh` 看它把票路由去哪，回填一個字進 `legs.tsv`：

| 票被路由成 | 記成 | 白話 |
|---|---|---|
| `needs-close` | `verdict=pass` | **審過了**，等裁決端關 |
| `ready-for-agent` | `verdict=bounce` | **退回重做**，`Bounces` +1 |
| `needs-triage` | `verdict=escalate` | **活做對了，但票上有一件沒人裁過的事** |
| 其他／棒死了沒路由 | `verdict=unknown` | 讀不到 |

**`escalate` 與 `bounce` 的差別是「誰要動」**：`bounce` 是叫實作端再做一次，
`escalate` 是叫裁決端做一個決定。`escalate` 不代表那一棒做壞了。

**為什麼要記這個欄位**：`issues/163` 量到連續 14 棒 review 全判 `pass`、
零退回，而裁決端後來自己在其中 6 棒找到缺陷。**沒有欄位記過審票棒判了什麼**，
所以那個落差只靠記憶看得見。`./tools/board.py` 底部印出這三個數的分佈。

## `Status:` 八個值，一句話一個

| 值 | 白話 |
|---|---|
| `draft` | **建了檔還沒寫內容。** `new_issue.sh` 一律先給這個。沒有人會被叫醒，要手動升格 |
| `needs-triage` | **等一個決定。** 有人要裁 |
| `needs-info` | **等一個還不存在的事實。** 答不出「誰要回答」——等的是資料或另一張票，不是人 |
| `ready-for-agent` | **寫清楚了，可以派實作。** 驗收條件在票上 |
| `needs-review` | **有人改完了，請審那份改動。** 只有這一個意思 |
| `needs-close` | **審過了，等關。** 只有裁決端能關 |
| `ready-for-human` | **要人自己動手。** 也是收尾閘門的正式出口 |
| `resolved` / `wontfix` | **關了。** 做了／不做 |

`draft`、`needs-info`、`ready-for-human` 三個**不會叫醒任何人**
（`inbox_scan.NEVER_WAKES`），但它們仍然是**未結**的票，QUEUE.md 照樣要有一列。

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

**沒有自由度**：`check_queue.py` 逐張比對，不合就紅
（`(a4)`，`check_queue.py:690`）。所以**只要改 `Status:` 就跟著改 `Stage:`**，
而 `close_ticket.sh` 會自己一起改。

`Status:` 說「下一步在誰那裡」，`Stage:` 說「那一步是什麼」——
兩個並存是刻意的（`session_role.py:80`）。

## `Owner:` 只有兩個值

`decider`（人或常駐 session）與 `push`（下一棒由鏈接手）。
**不要寫 session 的名字**——收件匣是精確比對，寫別的等於那張票對所有人不存在。

## 兩個計數器

| 欄位 | 誰加 | 到幾就停 | 怎麼放行 |
|---|---|---|---|
| `Bounces:` | review 棒退回時 | `≥ 2` 就不自動續棒（`push_driver.py:503`） | 裁決端自己看 |
| `Hits:` | 撞牆（預算／牆鐘）時 | `max_leg_hits`（預設 `2`）就 `exit 4` | 改成 `Hits: 0`，或 `--override-hits` |

**`Hits:` 那一行不要刪掉**——刪了會退回讀 append-only 的歷史，答案還是一樣。
要放它走就把值改成 `0`。

## 「我做完了，該寫什麼」

| 我剛做的事 | 寫 |
|---|---|
| 實作完成 | `needs-review` / `push`（鏈上）或 `decider` |
| 審過、沒問題 | `needs-close` / `decider` |
| 審完要退回 | `ready-for-agent` / `push`，`Bounces` +1 |
| 審完發現票上有沒裁的事 | `needs-triage` / `decider` |
| 裁決要求了新工作 | `ready-for-agent`，**不是** `needs-review` |
| 關票 | `./tools/close_ticket.sh <票檔>`，不要手改 |
