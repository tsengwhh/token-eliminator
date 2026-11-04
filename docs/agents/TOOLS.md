# 這些工具各自回答哪一個問題

**這是索引，不是說明書。** 每一支工具的判準、它蓋不到什麼、以及為什麼是這個判準，
都寫在它自己的 docstring 裡——**那裡是真相，這裡只告訴你哪一支值得打開。**

**投放進來的工具沒有一支會自己被想起來。** 上游 2026-08-18 量到：
兩棒 PUSH 在 `tools/mutate.sh` 交付七小時後，仍然用一個被明文禁止的方式還原突變
——**成因不是它們不守規則，是它們不知道那支工具存在。**

---

## 你要動手改東西

| 想做的事 | 工具 |
|---|---|
| 開一張票（票號要是原子的） | `new_issue.sh <feature> <slug> [decider\|push]` |
| 開票預檢：列出相關測試、新工具登記要求與禁改衝突 | `ticket_preflight.py <票檔>` |
| 開一棵 worktree（多 session 併行時一律用它） | `new_worktree.sh <name>` |
| 反向突變：確認測試真的量得到那個值 | `mutate.sh <檔案> <old> <new> [--expect-red <測試>] -- <測試指令>` |
| 把一棵 worktree 整合回主線（含驗證與清理） | `integrate.sh <worktree\|run-id>` |
| 清掉已併入、沒人持有的舊 worktree | `integrate.sh --prune`（預設只預覽，要加 `--yes`） |
| 樂觀整合（不排 verify 鎖；輸掉 race 自動重試最多 3 次；整合後由 `trunk_verify.sh` 驗 master） | `integrate.sh --post-merge <worktree> [-- <測試指令...>]` |
| 與 session 分離的有界服務：啟停、狀態與 log；預設 24 小時（`SERVICES_FOR` 可覆寫），可重跑 start；PUSH 只能查 status | `services.sh start\|stop\|status` |
| trunk 紅的查表報告：culprit、接手票、改動檔案、失敗區段與各節點單跑結果 | `trunk_red_report.py [--reruns N]`（預設 3 次；只報告，不開票） |
| 背景單一驗證者：驗 master、綠了用 CAS 推進 `verified` ref，紅了二分找 culprit 並通知（不自動 revert） | `trunk_verify.sh [--once \| --watch [--interval N] [--for SECONDS]]` |
| 一棵樹合批整合多條 branch + master、跑一次 verify | `integrate_batch.sh [--dry-run] <branch> [<branch>...]` |
| 印派 fast-lane subagent 的固定提示（只印，不建樹、不派 agent） | `subagent_brief.sh <票檔> [--worktree <名>]` |
| 關票（同時改票檔、佇列、封存三個檔案） | `close_ticket.sh <票檔>` |
| 重現最後一輪 Review 的突變，全被殺才關票並提交 | `close_reproduced.py <票檔>` |

**反向突變不要手打。** 那套動作有六步，其中一步（清 `tests/__pycache__`）漏掉時
**紅綠兩邊都可能是假的**——pytest 以「修改時間 + 檔案大小」決定要不要重編，
而同一秒內改完又改回、大小又沒變時兩個判準都看不出差異。`mutate.sh` 把六步收進來，
全程不碰版本控制。

**`--expect-red` 回答的是另一個問題**：突變被殺了，**但紅的是不是你指名的那一條**。
「拿掉 X 之後測試 Y 會紅」這種驗收條件，指名錯的時候它會當場印出實際紅的是哪幾條。

## 你要知道現在是什麼狀況

| 想知道的事 | 工具 |
|---|---|
| 未結的票、在飛的執行、哪張可以派而沒人在跑 | `board.py`（含〈現在可以派〉：空位、trunk 紅、哪些 ready 的票不撞在飛的 `Touches:`） |
| 同一份 board 資料的本機網頁（唯讀、127.0.0.1、`--for` 秒數到自己結束；VS Code Simple Browser 開它印出的網址） | `board_serve.py [--port 8765] [--for 28800]` |
| 佇列與票檔的第 1–3 行有沒有不一致 | `check_queue.py`（`--fix` 只改那三個值，敘述不動） |
| 現在有哪些 client session 在跑 | `roster.py` |
| 上一次驗證還算不算數（主線在期間動過嗎） | `needs_reverify.sh <worktree>` |
| 這棵樹的協定版本是不是舊的 | `needs_reinstall.sh` |
| 各 agent 的 skill 目錄（`.claude/skills`、`.agents/skills`）有沒有指向 `docs/agents/skills/` 的連結 | `link_skills.sh [<repo>]`（只建不刪；衝突 exit 3；install.sh 會跑） |
| 哪一支工具沒有任何人會叫它 | `dead_tool_scan.py` |
| 文件裡有沒有指向不存在檔案的引用 | `deadref.py` |
| `CLAUDE.md` 每一節改了幾次、還原過幾次、引用的事故解不解得到（手動跑，不進 board） | `rulebook_churn.py [--repo <path>] [--file <name>]` |
| 每組 agent＋model＋Level 的一次過率、弄紅 trunk、越界、成本與牆鐘（唯讀報表）；另列裁決端每個 agent 的次數、逾時、停給人與牆鐘 | `agent_scorecard.py [--repo <path>] [--legs <f>] [--red-history <f>]` |
| 一個 decider transcript 的成本是不是「前綴 × turns」（不是工具 I/O） | `context_profile.py <transcript.jsonl>` |

## 自動派工

| 想做的事 | 工具 |
|---|---|
| 一輪派工（派所有可派的票至容量上限） | `push_driver.py --dispatch-ready` |
| 背景自動派工（每 60 秒檢查一輪；8 小時超時） | `push_driver.py --watch [--interval N] [--for SECONDS]` |
| 檢查是否有待派票與派工器是否在掛 | `push_driver.py --needs-watcher`（exit 0 = 需要掛） |

**自動派工**（`--dispatch-ready` / `--watch`）遵循這些過濾器：
- `Owner: push` ＋ `ready-for-agent` 狀態
- 宣告了 `Touches:` 且不與現有 in-flight 重疊
- trunk 紅時不派任何票
- 從票頭 `Agent:` 欄位讀取 agent，預設 `claude`

## 一次性的實作端 session（PUSH）

| 想做的事 | 工具 |
|---|---|
| 依設定順序與剩餘額度選裁決端，列出排除理由 | `decider_select.py` |
| 無互動裁決端且 trunk 非紅時關 D0 交回，失敗起裁決 turn | `decider_loop.py --once`／`--watch [--interval N] [--for SECONDS]` |
| 起一次性的 headless 裁決 turn（目前只支援 claude） | `decider_turn.sh <agent> <event-file>` |
| 跑一棒 | `push_one.sh <票檔> implement\|review [--agent claude\|codex] [--model M]` |
| 記錄「這一棒是我殺掉的」 | `record_kill.py <run-id> [--reason <字串>]` |

**開第二個常駐 session 時要給它 `SESSION_ROLE=implementer`**：

```bash
SESSION_ROLE=implementer claude
```

角色解析的預設值是裁決端，所以**兩個乾淨的 session 就是兩個裁決端，而沒有任何東西會說**。
`push_one.sh` 起的每一棒已經自己帶著這個宣告，這一行是給你手開的第二個 session 用的。

**一棒被殺掉不會留下任何紀錄**——死掉與被殺留下同樣的痕跡，所以面板只能說「不知道它怎麼結束的」。
`record_kill.py` 是給**知道答案的那個人**寫下來的地方；它會拒絕一個鎖還有人持有的 run。

## 自己會跑、你不用叫的（hook）

`kill_guard.sh`、`pipeline_guard.sh`、`push_write_guard.sh`、`stop_gate.sh`、
`session_start_brief.sh`——註冊在設定檔裡（見 `settings-hooks.json`），
安裝時併進消費者的設定。**它們蓋不到什麼各自寫在自己的 docstring 裡，
而那一段是刻意寫的：「不在清單上」不等於「安全」。**

`push_stop_gate.sh`、`codex_stop_dispatch.sh`、`main_tree_guard.sh`、`verify_lock.sh`、
`verify_head_guard.sh`、`stop_gate_turn.py`、`rule_hit.py`、`session_role.py`、
`inbox_scan.py`、`protocol_ref.py`、`unmerged_work.py`、`close_ticket.py`、
`kill_guard.py`、`pipeline_guard.py`、`protocol_config.py`、`push_driver.py`、
`list_claude_sessions.py`、`telegram_parse.py`、`watcher_standdown.py`
——被上面那些呼叫，或被 `push_one.sh` 注入。**單獨執行它們沒有意義。**

## 通知

`telegram_watch.sh` 是使用者不在電腦前時唯一的管道，`notify.sh` 是送出那一端。
額度撞上限時（`quota_state.py`，`issues/246`），`telegram_watch.sh` 收到訊息會先回一則「額度不足、重置時間」，把叫醒延到重置後（上限 6 小時）；`quota_state.py` 壞了就照舊立刻叫醒。
交出訊息時會留下一個有時限的跟班（`--follow`，`issues/249`）：寬限期（`CLAUDE_TELEGRAM_FOLLOW_GRACE`，預設 180 秒）內 session 沒重掛，它就接手輪詢，把訊息存進 `$XDG_RUNTIME_DIR/claude-telegram-pending` 並回一則「session 沒有在聽」，不叫醒任何東西；壽命由 `timeout`（`CLAUDE_TELEGRAM_FOLLOW_MAX`，預設 6 小時）綁死。session 重掛 watcher 時，新的 watcher 會先讓跟班退位（SIGTERM，最多等 `CLAUDE_TELEGRAM_FOLLOW_YIELD` 秒）並先交付積存的訊息。
兩者都需要 `.env.notify`（範本是 `.env.notify.sample`）。
**沒掛上的那條線不會壞掉、也不會有人通知——訊息只是不會到。**
要刻意停用就用 `watcher_standdown.py` 宣告，**而不是讓它安靜地不在**。

## 依角色

每支工具檔頭有一行 `#: role: <角色>[, <角色>]`（`issues/244`）；**角色只是註解，執行期沒有東西讀它**，
`tests/test_every_tool_declares_its_role.py` 守著它與實際的掛載、import、本表一致。一支可以有兩個角色。

- **hook：Claude Code／Codex 的 hook 直接呼叫，或 hook 的本體**（11）：`agy_hook_adapter.py`、`codex_stop_dispatch.sh`、`kill_guard.py`、`kill_guard.sh`、`pipeline_guard.py`、`pipeline_guard.sh`、`push_stop_gate.sh`、`push_write_guard.sh`、`session_start_brief.sh`、`statusline.py`、`stop_gate.sh`
- **cli：人或 session 手動跑的指令**（41）：`agent_scorecard.py`、`agy_quota.py`、`auto_reinstall.sh`、`board.py`、`board_serve.py`、`check_queue.py`、`claude_quota.py`、`close_reproduced.py`、`close_ticket.sh`、`codex_quota.py`、`context_profile.py`、`dead_tool_scan.py`、`deadref.py`、`decider_loop.py`、`decider_select.py`、`decider_turn.sh`、`inbox_wait.py`、`integrate.sh`、`integrate_batch.sh`、`link_skills.sh`、`mutate.sh`、`needs_reinstall.sh`、`needs_reverify.sh`、`new_issue.sh`、`new_worktree.sh`、`notify.sh`、`premise_backfill.sh`、`prune_push_sessions.sh`、`push_driver.py`、`push_one.sh`、`record_kill.py`、`roster.py`、`rule_anchor_scan.py`、`rulebook_churn.py`、`seize.sh`、`services.sh`、`subagent_brief.sh`、`telegram_watch.sh`、`ticket_preflight.py`、`trunk_red_report.py`、`trunk_verify.sh`
- **lib：被其他工具 import 或 source**（25）：`codex_hooks.sh`、`agy_quota.py`、`board.py`、`check_queue.py`、`claude_quota.py`、`close_ticket.py`、`codex_quota.py`、`decider_select.py`、`inbox_wait.py`、`list_claude_sessions.py`、`main_tree_guard.sh`、`protocol_config.py`、`protocol_ref.py`、`push_driver.py`、`quota_state.py`、`record_decider.py`、`related_tests.py`、`repo_lock_scope.sh`、`repo_scope.py`、`roster.py`、`rule_anchor_scan.py`、`rule_hit.py`、`session_role.py`、`touches.py`、`unmerged_work.py`
- **internal：掃描、一次性、只被測試或其他工具以子行程呼叫**（15）：`codex_catalog.py`、`inbox_scan.py`、`manifest_scan.py`、`prune_push_sessions.py`、`queue_merge.py`、`quota_state.py`、`related_tests.py`、`rulebook_drift.py`、`stop_gate_turn.py`、`sweep_worktrees.sh`、`telegram_parse.py`、`unshippable_literal_scan.py`、`verify_head_guard.sh`、`verify_lock.sh`、`watcher_standdown.py`
