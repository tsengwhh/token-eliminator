---
name: work-ticket
description: 互動 session 要自己把票做完（快車道）時用——選票、take_ticket.sh 領票、派 build-to-spec subagent、integrate.sh 併回、決定自己審還是送審票棒。
---

# 互動 session 做票（快車道）

規則在 CLAUDE.md〈規格完整的票走快車道〉；這裡是動手那一刻的固定步驟。

**判準**：票已有 Decision、「明確不要做的」、突變驗收。**只限當前對話當場做**——不是當場做的，一律寫 `Owner: push`
（看板標「快車道沒人接」）。

1. **選票**：`./.protocol/tools/board.py` 看 `Priority:`。可以一次選幾張**互不重疊 `Touches:`** 的小票批次做（共用熱 cache）。
2. **領票**：`./.protocol/tools/take_ticket.sh <票檔>`；`exit 3`（有棒在飛）就換一張，不等；`exit 2` 是票頭不是 ready／implement 或主樹有未提交的票檔改動，照它印的現況處理，不要手改票頭硬領。它建 worktree 並印 brief。
3. **實作**：照 brief 派 `subagent_type: build-to-spec` subagent（Sonnet）；主迴圈只看結果與證據，不親自改碼。
   subagent 只跑覆蓋那段碼的測試檔，不跑 `make verify`；提示詞可用 `./.protocol/tools/subagent_brief.sh`。
   建樹被無主分支守衛拒絕時，依 [tools.md](../../tools.md) 處理。
   在 worktree 裡跑 `link_skills.sh` 一律帶 `"$PWD"`：不帶參數時它沿用環境裡的 `PROTOCOL_REPO_ROOT`，會寫到主樹（`issues/559`）。
4. **整合**：`./.protocol/tools/integrate.sh --post-merge <worktree> -- <覆蓋測試>`，照 [integration.md](../../integration.md)；全套由背景的 `trunk_verify.sh` 跑。
   遇 `exit 11`，依該文件〈`exit 11` 衝突自解與止損〉處理；需交裁決時走該段路由，成功整合才進下一步。
5. **路由（判斷步驟）**：**預設自己審、自己關**——照 [close-ticket](../close-ticket/SKILL.md) 自己重跑一發突變，
   重現之後、關票之前（送審則在送審之前）跑 `python3 ./.protocol/tools/lib/record_fastlane.py <票檔>`，把快車道成本與作動時間記進 legs.tsv；終點在等 `verified` 之前。記錄失敗只印警告，不擋路由。
   關票段寫明「審的人不是獨立棒」（〈速度優先於棒數〉，使用者 2026-08-30、2026-11-24 裁示）。
   **只有兩種情況改送 `Status: needs-review / Owner: push / Stage: review`**，由審票棒在背景獨立審、互動 session 直接接下一張：
   - ① 改到會卡住整條鏈的路徑：`.protocol/tools/push_one.sh`、`.protocol/tools/push_driver.py`、`.protocol/tools/decider_loop.py`、`.protocol/tools/integrate.sh`、`.protocol/tools/trunk_verify.sh`、`.protocol/tools/hooks/`；
   - ② 使用者明說要獨立審。
6. **context**：同一主題的票接著做；換主題才 `/clear`。

**不做**：不兼任裁決端（裁決交給 `decider_loop`，2026-11-01 裁決）；不處理別張票的 `needs-triage`。
