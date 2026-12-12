# 這些工具各自回答哪一個問題

**這份是索引，不是說明書。** 每支工具用什麼判準、有哪些情況它管不到、為什麼選這個判準，
都寫在它自己的 docstring 裡。**docstring 才是準的；這份只幫你找出該打開哪一支。**

**裝進來的工具不會自己被想起來。** 上游在 2026-08-18 量到一個例子：
`.protocol/tools/mutate.sh` 交付七小時後，還有兩棒 PUSH 用明文禁止的方式手動還原突變。
**原因不是它們不守規則，而是它們根本不知道有這支工具。**

---

## 你要動手改東西

| 想做的事 | 工具 |
|---|---|
| Python 工具要分開定位協定檔案與消費者 repo 內容 | `protocol_roots.py`（import `core_root()`／`repo_root()`；見下方〈Python 工具的根目錄〉） |
| 切一版只含工具的 release 分支，推到 GitHub 給其他電腦用 | `cut_release.py [--repo <path>] [--source <ref>]` |
| 切版並推上 GitHub（trunk 綠燈時自動做；手動時跑這支）。不投放 | `publish_release.sh [--repo <path>]` |
| 把 GitHub 上的上游回報 issue 收成本地 `needs-triage` 票，本地結案後關掉 issue | `import_issues.py --once \| --watch` |
| 在別台機器把協定的問題開成協定 repo 的 GitHub issue（關鍵字「回報上游GITHUB」） | `report_upstream.sh <草稿檔>` |
| 開一張票（票號的配發是原子的） | `new_issue.sh <feature> <slug> [decider\|push]` |
| 檢查票的「## 前提查證」標題（CLI／派棒）與 `Template: v2` 章節閘門（供 `check_queue.py` 呼叫） | `premise_gate.py <票檔>` |
| 開票預檢：列出相關測試、行數餘裕、測試替身、新工具要登記的地方、`architecture.md` 要同步檢查的章節，以及跟「不要改」清單的衝突 | `ticket_preflight.py <票檔>` |
| 開發端 pytest 的 worker 數（棒與 `integrate.sh` 相關測試共用；`push_pytest_addopts` 或核心數//3）。lib，被 source，不直接執行 | `lib/pytest_par.sh`（`pytest_par <python> <core_root>`） |
| 開一棵 worktree（多個 session 併行時一律用它） | `new_worktree.sh fix-<票號> --branch` |
| 反向突變：確認測試真的量得到那個值 | `mutate.sh <檔案> <old> <new> [--expect-red <測試>] [--record <票檔>] -- <測試指令>` |
| 把一棵 worktree 整合回主線，連同驗證與清理 | `integrate.sh <worktree\|run-id>` |
| 文件類改動（票、`docs/`、`CLAUDE.md`、skills）從 worktree 落地到 master：同一把排隊鎖、路徑白名單、認領／票頭快照／`Red:`／`Origin:`／`Blocker:` 同值未結票去重（exit 8）；不收程式碼、不碰 `QUEUE.md` | `land.sh <worktree> [--claims <檔>] [--snapshot <檔>]` |
| 清掉已經併入、也沒人持有的舊 worktree | `integrate.sh --prune`（預設只預覽，要加 `--yes`） |
| 排隊整合：先取排隊鎖、再取讓路鎖；逾時及重試規則見 [integration.md](integration.md)〈整合與 trunk 驗證互相讓路〉；整合後由 `trunk_verify.sh` 驗 master | `integrate.sh --post-merge <worktree> [-- <測試指令...>]` |
| 整合遇 `exit 11`：保留衝突現場，stderr 列衝突檔與 master commit 摘要；自解、重試與止損依 [integration.md](integration.md)〈`exit 11` 衝突自解與止損〉 | `integrate.sh`（一般與 `--post-merge` 模式） |
| 管理跟 session 脫鉤、有時限的背景服務：啟動、停止、看狀態與 log。預設跑 24 小時（可用 `SERVICES_FOR` 覆寫），start 可以重跑；PUSH 只能查 status | `services.sh start\|stop\|status [<service>...]` |
| trunk 紅時的查表報告：culprit、接手的票、改了哪些檔案、失敗的區段，以及每個節點單獨重跑的結果 | `trunk_red_report.py [--reruns N]`（預設 3 次；只報告，不開票） |
| trunk 紅燈時的遠端緊急 revert：僅針對 `verified..master` 內的單親 commit 在獨立 worktree 做純 `git revert --no-edit` 並經 `integrate.sh --post-merge` 落地 | `remote_revert.sh <sha>` |
| 背景的單一驗證者：驗 master，綠了就用 CAS 推進 `verified` ref，紅了就二分找出 culprit 並通知（不會自動 revert） | `trunk_verify.sh [--once \| --watch [--interval N] [--for SECONDS]]` |
| 原子領回 ready implement 票給互動快車道，建 worktree 並印提示 | `take_ticket.sh <票檔>` |
| 記錄快車道的成本與作動時間（重現突變後、關票或送審前） | `python3 ./.protocol/tools/lib/record_fastlane.py <票檔> [--now <ISO>]` |
| 印出派 fast-lane subagent 用的固定提示（只印，不建樹、也不派 agent） | `subagent_brief.sh <票檔> [--worktree <名>]` |
| 關票（票檔、佇列、封存三個檔案一起改）；共用守衛失敗 exit 6 並還原，`close_reproduced.py` 同樣傳回 6，處理見 [關票共用阻塞](integration.md#關票共用阻塞) | `close_ticket.sh <票檔>` |
| 在主樹檢查最後一輪 Review 的 `重現：` 行與紅綠輸出（不重跑突變；票頭 `Mutation: none` 且 Review 僅有 `重現：不適用 — <理由>` 時免突變），或無 Review 時驗 `review_policy`（僅放行票頭與估算皆為 L1 且不在例外清單）並於隔離樹重跑 Resolution 突變，通過才關票並提交 | `close_reproduced.py <票檔>` |
| 只在指定 worktree 檢查 Review（無 Review 時為 Resolution）的 `重現：` 行與紅綠輸出（不重跑突變），不關票、不修改主樹；PUSH close 的後續落地依 [close 角色契約](roles/close.md) | `close_reproduced.py --replay-only --tree <worktree> <票檔>` |

`ticket_preflight.py` 的〈行數餘裕〉在 repo 有行數棘輪測試時，列出 `Touches:` 中適用且存在的檔案之實際行數、上限與剩餘行數；剩餘不到 20 行就警告，沒有棘輪測試則明示不適用。
〈會受介面改動影響的測試替身〉以 `Touches:` 中的工具 Python 模組為對象，列出匯入該模組或含其路徑字串、且含 `monkeypatch.setattr`／`mock.patch` 的測試檔與替換字串出現總次數，排除 `Touches:` 已列的測試檔。
替身清單是啟發式提示，不追別名；兩段皆不影響 exit code。開票端處理警告與介面變更授權的步驟見 [open-ticket](skills/open-ticket/SKILL.md#步驟)。

`services.sh` 不帶名稱時操作整組；帶名稱時只操作指定服務，依腳本固定清單順序、重複名稱只算一次。
任何名稱不認得都會在取鎖與啟停前拒絕整個指令（stderr 列出可用名稱，exit 2）。
只重啟派工器用 `./.protocol/tools/services.sh stop push_driver` 再 `./.protocol/tools/services.sh start push_driver`；
停派工器仍會終止在飛的 PUSH 棒。整組刻意停用的 `stopped` 標記只由不帶名稱的 stop 寫入、start 清除；
指定名稱的啟停不碰標記。start 只有包含 `decider_loop` 才呼叫 `session_role.py --claim-decider`。
任何 start（含具名）都先檢查全 repo 的無主未併回程式碼分支；有則 exit 2，列出分支與 worktree，先併回或丟棄後再啟動。stop／status 不受此檢查影響。

`new_worktree.sh --branch` 以既有票號歸屬解析器檢查名稱；PUSH 棒與 `--detach` 放行。
臨時無主分支僅在整組 `stopped` 標記存在時放行，重啟服務前須先併回或丟棄。

**反向突變不要手動做。** 整套動作有六步，其中清 `tests/__pycache__` 那一步一漏掉，
**紅燈和綠燈都可能是假的**。pytest 靠「修改時間 + 檔案大小」判斷要不要重新編譯，
如果在同一秒內改完又改回、檔案大小也沒變，這兩個判準都看不出差別。
`mutate.sh` 把六步都包好了，而且全程不碰版本控制。

**`--expect-red` 管的是另一件事**：突變確實被殺了，**但紅掉的是不是你指名的那一條測試？**
驗收條件寫成「拿掉 X 之後測試 Y 會紅」時，要是指名錯了，它會當場印出實際紅的是哪幾條。

**`--record <票檔>`**（可與 `--expect-red` 交錯）：只有 exit 0（突變被殺）時，把一行 `重現：./.protocol/tools/mutate.sh …`（單引號引用、不含 `--record`）與本次 stdout 全文的 `text` 區塊附加到票檔結尾；呼叫者須先寫好 `## Resolution…` 或 `## Review（…）` 標題，工具不找段落、不改票頭、不 commit。其他 exit 或參數含換行時不寫並在 stderr 說明；目標票檔不存在時 exit 2。

### 文件與工具用法的路徑

規則書、設定與操作文件引用協定檔案時，協定 repo 和消費者一律經由 `.protocol/`；
從 repo 絕對路徑呼叫也用 `"$REPO"/.protocol/tools/<工具>`。引用消費者自己的實體路徑時，
才在該行以 `mount-literal` 標記並說明理由。
新增標記時，`tests/test_protocol_mount_paths.py` 的 `MOUNT_LITERAL_LIMIT` 改成加標記後實測的行數，不留空位；
反向突變是把上限減 1，`test_mount_literal_exemptions_stay_within_limit` 應紅。

新增工具或修改 `#: usage:` 標頭時，指令同樣使用掛載寫法，並同步本索引；
`CLAUDE.md` 只保留常用入口，其中已有的用法才需同步，保留旗標與參數，不做路徑正規化。
`CLAUDE.md` 含有 `.protocol/docs/agents/tools.md` 路徑且 core 的索引檔存在時，
`.protocol/tools/internal/rulebook_drift.py` 以索引模式檢查：本索引須提及每支帶用法標頭的工具檔名；
規則書中工具名稱與 `<` 或 `[` 同行時，另須包含與標頭逐字相同的完整用法。
說明文字或註解若因此被當成用法行，將工具名稱與這些符號分行。
掛載路徑掃描刻意略過程式註解與 docstring，工具用法標頭由這支 drift 檢查核對。

### Python 工具的根目錄

寫 Python 工具時，從 `protocol_roots` 匯入 `core_root()`／`repo_root()`，不要各自從 `__file__` 推 repo 根目錄。
協定檔案用 `core_root()`，消費者 repo 內容用 `repo_root()`；路徑分類見 `.protocol/tools/lib/protocol_roots.py` 的 docstring。
`repo_root()` 以非空的 `PROTOCOL_REPO_ROOT` 經 `Path.resolve()` 後為準；未設或空字串時，core root 有 `.protocol-core` 標記（掛載的版本目錄）
就取 cwd 的 `git rev-parse --show-toplevel`，不在 git repo 裡 exit 2；沒有標記（協定 repo 本身）回傳 `core_root()`。
所以在消費者執行協定工具時，cwd 要在那個 repo 裡；shell 端 `protocol_roots.sh` 的 `PROTOCOL_REPO_ROOT` 預設值同一條規則。
需要 tools 內 import 的 Python 入口，在第一個 tools 內 import 前放置 `Tool import bootstrap` 區塊，由 `Path(__file__).resolve()` 向上找最近的 tools 目錄，將 `.protocol/tools/`、`.protocol/tools/lib/`、`.protocol/tools/internal/` 加入 `sys.path`；不依賴 cwd 或 PYTHONPATH。`static_scan.py` 的 layout 類檢查每個入口的區塊是已知的兩種之一、且在第一個 tools 內 import 之前；`tests/test_static_scan.py` 在四種目錄、外部 cwd 與 Python `-I` 下執行這兩種區塊。

### 工具的 fixture 與隔離入口檢查

在協定 repo 的測試中複製工具，用 `tests/toolfiles.py` 的 `copy_tool(name, tools_dir)`；只取得目標路徑用 `tool_path(name, base)`。helper 依真實來源保留相對目錄，缺檔或同名衝突會失敗；fixture 仍須補齊執行所需依賴。其行為由 `tests/test_toolfiles.py` 覆蓋。

新增頂層 CLI 時，同步在 `tests/test_tools_cli_isolation.py` 登記經查證無副作用的 probe 參數及預期 exit code；只有確認先解析 help 才執行動作的入口才放進 `HELP_ENTRIES`。該測試以隔離的 core、消費者與狀態目錄，在外部 cwd、無 PYTHONPATH 下執行；Python 入口另用 `-I`。未知或過時的 probe 由完整性斷言擋住。

工具依第一個 role 放在 .protocol/tools/、.protocol/tools/hooks/、.protocol/tools/lib/、.protocol/tools/internal/；全檔 role 守衛不留過渡豁免。搬檔與現行引用必須一起提交，不留相容 symlink。

## 你要知道現在是什麼狀況

| 想知道的事 | 工具 |
|---|---|
| 未結的票、在飛的執行，以及哪些票可以派卻沒人在跑 | `board.py`（含〈現在可以派〉：空位、trunk 紅、哪些 ready 的票不撞在飛的 `Touches:`） |
| 同一份 board 資料的本機網頁版：唯讀、只聽 127.0.0.1，跑滿 `--for` 秒數就自己結束；用 VS Code 的 Simple Browser 開它印出的網址 | `board_serve.py [--port 8765] [--for 28800]` |
| 全機一個入口：列出各 repo 的看板並轉址過去 | `board_hub.py [--port 8765] [--for 28800]` |
| 票頭合法值、轉移表與保留原文的讀寫（lib） | `python3 ./.protocol/tools/lib/ticket_header.py set [--status S] [--owner O] <file>`；`get <Key>` 從 stdin 讀票，`get Stage` 由 Status 推導，其餘欄位保留大小寫；`--stage` 僅供相容，會被忽略；舊 Stage 行由工具同步 |
| 票頭與交接是否合法 | `check_queue.py`（只檢查；舊 Stage 行不合法或與 Status 不符時只警告） |
| 現在有哪些 client session 在跑 | `roster.py` |
| 上一次驗證還算不算數（這段時間主線有沒有動過） | `needs_reverify.sh <worktree>` |
| 這棵樹的協定版本是不是舊了 | `needs_reinstall.sh` |
| 協定的版本目錄快取、每個 repo 的鎖檔、清理舊版（433／435 的底層） | `protocol_core.py` |
| 各 agent 的 skill 目錄（`.claude/skills`、`.agents/skills`）有沒有指向 `.protocol/docs/agents/skills/` 的連結 | `link_skills.sh [<repo>]`（只建不刪；衝突 exit 3；install.sh 會跑） |
| 哪一支工具沒有任何人會呼叫 | `dead_tool_scan.py` |
| 收集到的測試條數有沒有超過 `tests/test_count_cap.txt` 的棘輪上限，加上 `tests/test_count_cap.d/*.txt` 每票增量（`make verify-steps` 在 pytest 之後跑；只印提示，不改上限檔；不投放給消費者） | `check_test_count.py [--cap-file PATH]` |
| 文件裡有沒有指向不存在檔案的引用 | `deadref.py` |
| `CLAUDE.md` 每一節改了幾次、被還原過幾次、引用的事故查不查得到（手動跑，不會出現在 board） | `rulebook_churn.py [--repo <path>] [--file <name>]` |
| 每組 agent＋model＋Level 的一次過、一次做對、弄紅 trunk 的次數、越界、成本與牆鐘（唯讀報表）；另列審核端品質與開發 → 審核交叉表（放行票數、漏網弄紅率）、裁決端每個 agent 的次數、逾時、停下來等人的次數與牆鐘，以及規格缺口（按章節）票數表 | `agent_scorecard.py [--days N] [--repo <path>] [--legs <f>] [--red-history <f>]`（`N > 0` 只計近 N 天的紀錄，預設 `0` 為全歷史） |
| 固定考題的隔離重播與規則消融：每筆 runner 在獨立臨時目錄執行、剝除 expected，失敗仍計入分母；JSON 按 variant 輸出準確率、攔截率、誤殺率、成本及實測耗時中位數 | `eval_replay.py --manifest <path> --runner <cmd> [--variant <name>...] [--timeout <sec>] [--json]`（runner 指令以 shlex 解析，最後附 case_input.json 路徑；相對路徑以臨時目錄解析，建議使用絕對路徑） |
| 區間成本報表：今天／近 24h／近 N 天總額、每日趨勢、依 model／票類／階段拆解、最貴票排行與異常值揭露（唯讀報表） | `cost_report.py [--days N] [--top N] [--json]` |
| 某個 decider transcript 的成本，是不是主要來自「前綴 × turns」，而不是工具 I/O | `context_profile.py <transcript.jsonl>` |

## 自動派工

| 想做的事 | 工具 |
|---|---|
| 跑一輪派工：把所有能派的票派出去，直到容量上限 | `push_driver.py --dispatch-ready` |
| 在背景自動派工：每 60 秒檢查一輪，8 小時後結束 | `push_driver.py --watch [--interval N] [--for SECONDS]` |
| 檢查有沒有待派的票、派工器有沒有在跑 | `push_driver.py --needs-watcher`（exit 0 = 需要掛） |
| 解除連續撞牆鐘熔斷（`issues/776`；狀態在 push_driver 鎖旁的 `host_health.json`，`--watch` 冷啟動也會清，源碼熱重載不清） | `push_driver.py --reset-health-breaker` |

**自動派工**（`--dispatch-ready` / `--watch`）的救援、ready/review 合併排序、兩輪選擇與 branch 交接見 [dispatch skill](skills/dispatch/SKILL.md)。
- `Owner: push`，有宣告 `Touches:`；重疊候選依 [protocol-config.md](protocol-config.md) 的 `touches_mode` 篩選，啟動器限制亦見該處
- ready/review 合併佇列排序見上方 dispatch skill；`After:` 仍阻擋未落地依賴
- trunk 紅時只派有 `Red:` 的票
- agent 的票頭優先、實作繼承與審核重選規則見 [dispatch skill](skills/dispatch/SKILL.md#派工參數)；固定票頭不可用時等待，自動備援限當前角色池

## 一次性的實作端 session（PUSH）

| 想做的事 | 工具 |
|---|---|
| 依角色政策選派；close／triage 委派裁決選派器，`--launch` 重讀入場政策，`--manual` 僅供當次人工例外（見 [dispatch](skills/dispatch/SKILL.md)） | `agent_pick.py [--stage implement\|review\|close\|triage] [--exclude <agent>] [--launch] [--preferred <agent>] [--manual] [--json]` |
| 依設定的權重和剩餘額度挑出裁決端，並列出每個被排除的理由 | `decider_select.py` |
| 無互動裁決端時自動關掉 D0 交回（`close_reproduced.py`）；共用阻塞 exit 6 走 [關票熔斷](integration.md#關票共用阻塞) 與 `blocker-` 修復開票回合，其餘關不掉、trunk 紅（`red-`）、累積 flake（`flake-`）、`needs-info` 重查或定期健康檢核（`audit-`）時起裁決 turn | `decider_loop.py --once`／`--watch [--interval N] [--for SECONDS]` |
| Telegram 訊息的唯一消費者：在固定的 `.worktrees/remote-chat` 跑 turn，改動經 `land.sh` 落地；不看裁決租約（`issues/485`） | `remote_chat.py --once`／`--watch [--interval N] [--for SECONDS]` |
| 一次性的遠端對話 turn（角色 `remote`、固定 claude、不給 Agent），先讀 [remote 角色契約](roles/remote.md)，再依其引用的 skill 判斷意圖與確認寫入 | `remote_chat_turn.sh <tree> <event-file> <session-id> new|resume` |
| 起一次性的 headless 裁決 turn（支援 claude／codex／agy），先讀 [decider 角色契約](roles/decider.md)，依事件選 skill；`--tree` 讓它在指定 worktree 跑 | `decider_turn.sh [--tree <worktree>] <agent> <event-file>` |
| 裁決 turn 要改主體以外的票之前先認領（一票同時一個持有者）；`--release` 放掉整份認領；認領是 flock，隨 turn 程序結束而放（`--rebind <票檔> <pid>` 是 loop 內部用） | `claim_ticket.sh <票檔>`、`claim_ticket.sh --release <claims 檔>`、`claim_ticket.sh --rebind <票檔> <pid>` |
| 跑一棒 | `push_one.sh <票檔> implement\|review [--agent claude\|codex\|agy] [--model M] [--foreground]`（預設立刻回傳 run id、棒脫離呼叫者的 session；`--foreground` 同步） |
| 記錄「這一棒是我殺掉的」 | `record_kill.py <run-id> [--reason <字串>]` |

`decider_turn.sh` 與 `remote_chat_turn.sh` 在啟動 CLI 前檢查各自的角色契約；缺檔或不可讀時，stderr 列出契約路徑並 exit 2。確認使用的協定版本含有契約檔且掛載可讀，再重試 turn。

`decider_loop.py` 的紅燈等待上限由環境變數 `CLAUDE_DECIDER_RED_WAIT_SECONDS` 設定（秒，預設 `1800`）；未設、空字串或無法轉成浮點數時使用預設值，設 `0` 即不等。這不是 `.protocol.json` 的設定鍵；等待與開票條件見 [整合規則](integration.md)〈master 紅了〉。

**開第二個常駐 session 時，要給它 `SESSION_ROLE=implementer`**：

```bash
SESSION_ROLE=implementer claude
```

`decider_loop` 在跑時，未明示角色的互動 session 會自動退為 `implementer`；`decider_loop` 沒跑時則由 `decider.pid` 單例先到先得，第二個 session 自動是 `implementer`。需要明確確保該 session 不搶裁決租約時，仍加上 `SESSION_ROLE=implementer`。
`push_one.sh` 起的每一棒都已經自己帶了這個宣告；這一行是給你手動開的第二個 session 用的。

**人工殺棒的原因要另行記錄。** 自己死掉和被人殺掉留下的痕跡一模一樣，所以面板只能顯示「不知道它是怎麼結束的」。
`record_kill.py` 讓**知道答案的人**把它寫下來；如果那個 run 的鎖還有人持有，它會拒絕記錄。

### 裁決回合上限與延後通知

`decider_loop` 只計入實際啟動的模型回合；`close_reproduced.py` 的 exit 3 退避與共用阻塞熔斷跳過不計入。計數保存在程序記憶體，重啟後歸零。

- **逐票關票上限**：同票在本地日期內最多啟動 2 個 `close-` 回合。再次關票失敗而需起第 3 個回合時，loop 在整合佇列鎖內將票改成 `ready-for-human / decider`，追加 `## 關票回合達上限（<日期>）`（含最後 exit 碼與 stderr 末 20 行）、commit 並通知。先讀該段判斷失敗原因並處理，再決定票的路由；跨日不會自動解除停放，同日重新送關仍受原計數限制。
- **整體每小時預算**：滑動 60 分鐘達 `decider_max_turns_per_hour` 時，延後所有新模型回合，已在跑的繼續執行；通知一次並列出事件前綴計數，視窗內數量回落後自動恢復，不另通知。預設值、停用方式與本機覆寫見 [設定表](protocol-config.md) 的同名鍵。
- **排程延後**：名額滿時 log 列出 lane、佔用者 prefix／subject 與已等分鐘數；預算滿時列出每小時上限。排程器內同一事件連續延後達 30 分鐘再通知一次；成功啟動或被丟棄會清掉延後計時與通知狀態。依 log 的原因判斷是等待名額、等待預算恢復，或需處理佔用回合的阻塞。

### PUSH 棒的牆鐘與進度監看

`push_one.sh` 的環境變數如下；派工時如何處理上限與停損，見 [dispatch skill](skills/dispatch/SKILL.md)。
下表提到的 `.protocol.json` 設定值均包含 [本機操作參數覆寫](protocol-config.md#本機操作參數覆寫) 的有效值；環境變數仍優先。

| 環境變數 | 預設值 | 用途 |
|---|---|---|
| `CLAUDE_PUSH_CLAUDE_WALL_CLOCK_TIMEOUT_SECONDS` | `1800` | Claude 棒的牆鐘上限（秒）；未設時讀 `.protocol.json` 的 `agent_wall_clock_seconds` |
| `CLAUDE_PUSH_CODEX_WALL_CLOCK_TIMEOUT_SECONDS` | `1800` | Codex 棒的牆鐘上限（秒）；停滯偵測與 Claude 共用同一個 watcher；未設時讀 `.protocol.json` 的 `agent_wall_clock_seconds` |
| `CLAUDE_PUSH_WALL_CLOCK_TIMEOUT_SECONDS` | `1800` | agy 棒的牆鐘上限（秒）；停滯偵測看 `--log-file` 的 agy log；未設時讀 `.protocol.json` 的 `agent_wall_clock_seconds` |
| `CLAUDE_PUSH_STALL_POLL_SECONDS` | `60` | PUSH 棒進度監看的輪詢間隔（秒） |
| `CLAUDE_PUSH_STALL_SECONDS` | `660` | Claude transcript／Codex `--json` 輸出檔／agy `--log-file` mtime 未更新多久後終止（秒）；檔案尚未出現時從啟動起算；也可由 `.protocol.json` 的 `agent_stall_seconds` 各 agent 設定 |
| `CLAUDE_PUSH_NO_COMMIT_SECONDS` | `1200` | PUSH 棒沒 commit 的通知門檻（秒）；基準取本棒啟動與 branch 上最新未併入 master 的 commit 的 committer 時間中較晚者 |
| `CLAUDE_PUSH_NOTIFY_BIN` | `.protocol/tools/notify.sh` | 覆寫 PUSH 棒監看通知的執行檔，供測試替換 |

自動終止會記錄 `terminal_reason=wall_clock` 或 `stalled`；兩者同時發生時以 `stalled` 為準，看板顯示對應提示。
在飛的棒有 `.no-commit` 標記時，看板顯示「⚠ N 分鐘沒 commit」；新 commit 會清除標記，之後再次超過門檻可再通知。
監看程序隨棒結束而收掉；牆鐘或停滯終止後沿用既有的 branch 續棒與失敗處理。被停滯或牆鐘收掉時，工作樹的改動（不含 `.scratch/`）由 `push_one_ops.py salvage` 自動提交成 `wip(killed): <reason> <run_id>`，下一棒經 `previous_branch` 接手。

本批內部工具（掃描器、版本快取、額度狀態與驗證鎖）位於 `.protocol/tools/internal/`；
公開 CLI 與 wrapper 仍在 `.protocol/tools/`，已搬的 hook 位於 `.protocol/tools/hooks/`。

## 自己會跑、你不用叫的（hook）

`kill_guard.sh`、`pipeline_guard.sh`、`push_suite_guard.sh`、`push_write_guard.sh`、`remote_guard.sh`、`stop_gate.sh`、
`session_start_brief.sh` 這幾支註冊在設定檔裡（見 `settings-hooks.json`），
安裝時會併進消費者的設定。**每一支管不到哪些情況，都寫在它自己的 docstring 裡，
這段是刻意寫的：「不在清單上」不等於「安全」。**

`remote_guard.sh` 只在 `SESSION_ROLE=remote` 啟用，操作範圍見 [remote-chat skill](skills/remote-chat/SKILL.md#寫入與回覆)。
它以 cwd 的工作樹頂層為路徑基準；寫入工具檢查路徑但不解析目標 symlink。Bash 採有界靜態解析（不執行或展開 shell、具巢狀上限）區分命令位置與字面引數／註解／quoted heredoc 資料，仍攔直接呼叫、常見包裝（`env`/`timeout`/`command`/`bash`/`sh`/`python3`）、串接命令、會展開的命令替換（雙引號與 unquoted heredoc）、`bash -c` 與 shell 讀 heredoc；`services.sh start/stop` 限制僅套用於實際服務呼叫。遇語法無法解析、動態命令位置、管線送入 shell 或巢狀超限時明確拒絕並提示改用簡單靜態指令（hook 外殼於非預期執行錯誤時仍放行）。
它是提早阻擋的寫法層，非任意 shell 完整沙箱，落地時的路徑白名單仍由 `land.sh` 檢查。

`push_stop_gate.sh`、`codex_stop_dispatch.sh`、`main_tree_guard.sh`、`verify_lock.sh`、
`verify_head_guard.sh`、`stop_gate_turn.py`、`rule_hit.py`、`session_role.py`、
`inbox_scan.py`、`protocol_ref.py`、`unmerged_work.py`、`close_ticket.py`、
`kill_guard.py`、`pipeline_guard.py`、`protocol_config.py`、
`legs_tsv.py`、`list_claude_sessions.py`、`telegram_parse.py`、`watcher_standdown.py`
這些是被上面那些呼叫，或由 `push_one.sh` 注入的。**單獨執行它們沒有意義。**

## 通知

使用者不在電腦前時，`telegram_watch.sh` 是唯一的聯絡管道，`notify.sh` 則是負責送出的那一端。`notify.sh` 會在搜尋 `.env.notify` 與呼叫 `curl` 之前驗證訊息內容：缺參數、空字串或僅含 POSIX 空白（空格、tab、CR、LF 等）時，stderr 印出不含憑證的輸入診斷並 `exit 2`，不發送；有效訊息（含前後空白）原樣傳送。

額度用完時（`quota_state.py`，`issues/246`），`telegram_watch.sh` 收到訊息會先回一則「額度不足」並附上重置時間，等重置之後才叫醒 session（最多延 6 小時）。如果 `quota_state.py` 壞了，就照舊立刻叫醒。

把訊息交出去時，它會留下一個有時限的跟班（`--follow`，`issues/249`）。如果 session 在寬限期內（`CLAUDE_TELEGRAM_FOLLOW_GRACE`，預設 180 秒）沒有重新掛上 watcher，跟班就接手輪詢：把訊息存進 `$XDG_RUNTIME_DIR/claude-telegram-pending`，回一則「session 沒有在聽」，但不叫醒任何東西。跟班的壽命由 `timeout` 綁死（`CLAUDE_TELEGRAM_FOLLOW_MAX`，預設 6 小時）。session 重新掛上 watcher 時，新的 watcher 會先請跟班退場（送 SIGTERM，最多等 `CLAUDE_TELEGRAM_FOLLOW_YIELD` 秒），再把積存的訊息交出去。

兩支都需要 `.env.notify`（範本是 `.env.notify.sample`）。
**這條線沒掛上時不會報錯，也不會有人通知你，訊息就是收不到。**
要刻意停用，請用 `watcher_standdown.py` 宣告，**不要讓它安靜地不在**。

## 依角色

每支工具的檔頭都有一行 `#: role: <角色>[, <角色>]`（`issues/244`），一支工具可以有兩個角色。
**角色只是註解，執行時沒有任何東西會讀它**；`static_scan.py` 的 layout 類檢查它跟實際的掛載、import 以及下面這份清單一致。

新增或搬動工具時，依第一個 `#: role:` 行定位：`cli`／`cli, lib` 留在 `.protocol/tools/`，
`hook`／`hook, lib` 放在 `.protocol/tools/hooks/`，`lib`／`lib, internal` 放在 `.protocol/tools/lib/`，`internal`／`internal, lib` 與 marker 資料檔放在 `.protocol/tools/internal/`。第一個角色決定目錄；同一類檢查目錄與角色一致。
搬動 hook 時，更新所有現行引用，包含 `.claude/settings.json` 與 `.protocol/docs/agents/settings-hooks.json`；
`static_scan.py` 的 tool_refs 類檢查兩份設定的 `command` 內每個 `.protocol/tools/...` 引用存在。
這條守衛只量檔案存在性；確認 hook 實際執行仍須觸發對應事件。

- **hook：由 Claude Code／Codex／Agy 的 hook 直接呼叫，或本身就是 hook 的主體**（15）：`agy_hook_adapter.py`、`codex_stop_dispatch.sh`、`kill_guard.py`、`kill_guard.sh`、`pipeline_guard.py`、`pipeline_guard.sh`、`push_stop_gate.sh`、`push_suite_guard.py`、`push_suite_guard.sh`、`push_write_guard.sh`、`remote_guard.py`、`remote_guard.sh`、`session_start_brief.sh`、`statusline.py`、`stop_gate.sh`
- **cli：人或 session 手動執行的指令**（58）：`agent_pick.py`、`agent_scorecard.py`、`agy_quota.py`、`auto_reinstall.sh`、`board.py`、`board_hub.py`、`board_serve.py`、`check_queue.py`、`check_test_count.py`、`claim_ticket.sh`、`claude_quota.py`、`close_reproduced.py`、`close_ticket.sh`、`codex_quota.py`、`context_profile.py`、`cost_report.py`、`cut_release.py`、`dead_tool_scan.py`、`deadref.py`、`decider_loop.py`、`decider_select.py`、`decider_turn.sh`、`eval_replay.py`、`fastlane_session.py`、`import_issues.py`、`inbox_wait.py`、`integrate.sh`、`land.sh`、`link_skills.sh`、`mutate.sh`、`needs_reinstall.sh`、`needs_reverify.sh`、`new_issue.sh`、`new_worktree.sh`、`notify.sh`、`premise_backfill.sh`、`premise_gate.py`、`prune_push_sessions.sh`、`publish_release.sh`、`push_driver.py`、`push_one.sh`、`record_fastlane.py`、`record_kill.py`、`remote_chat.py`、`remote_chat_turn.sh`、`remote_revert.sh`、`report_upstream.sh`、`roster.py`、`rule_anchor_scan.py`、`rulebook_churn.py`、`seize.sh`、`services.sh`、`subagent_brief.sh`、`take_ticket.sh`、`telegram_watch.sh`、`ticket_preflight.py`、`trunk_red_report.py`、`trunk_verify.sh`
- **lib：被其他工具 import 或 source，也可保留供其他工具呼叫的直接執行入口**（56）：`agent_pick.py`、`agent_runner.py`、`agy_quota.py`、`board.py`、`board_model.py`、`board_registry.py`、`check_queue.py`、`claude_quota.py`、`close_ticket.py`、`codex_hooks.sh`、`codex_quota.py`、`codex_session.py`、`cost_report.py`、`decider_loop.py`、`decider_select.py`、`fastlane_session.py`、`file_length_limits.py`、`inbox_scan.py`、`inbox_wait.py`、`legs_tsv.py`、`list_claude_sessions.py`、`loop_lock.py`、`main_tree_guard.sh`、`pipeline_guard.py`、`premise_gate.py`、`protocol_config.py`、`protocol_core.py`、`protocol_ref.py`、`protocol_roots.py`、`protocol_roots.sh`、`push_driver.py`、`push_state.py`、`push_suite_guard.py`、`pytest_par.sh`、`quota_cache.py`、`quota_state.py`、`record_decider.py`、`record_fastlane.py`、`related_tests.py`、`remote_guard.py`、`repo_lock_scope.sh`、`repo_scope.py`、`review_policy.py`、`roster.py`、`rule_anchor_scan.py`、`rule_hit.py`、`run_state.py`、`services_registry.py`、`session_role.py`、`ticket_header.py`、`ticket_level.py`、`ticket_markdown.py`、`token_prices.py`、`touches.py`、`trunk_state.py`、`unmerged_work.py`
- **internal：掃描用、一次性，或只被測試及其他工具以子行程呼叫**（17）：`codex_catalog.py`、`inbox_scan.py`、`manifest_scan.py`、`protocol_core.py`、`prune_push_sessions.py`、`queue_merge.py`、`quota_state.py`、`related_tests.py`、`rulebook_drift.py`、`static_scan.py`、`stop_gate_turn.py`、`sweep_worktrees.sh`、`telegram_parse.py`、`unshippable_literal_scan.py`、`verify_head_guard.sh`、`verify_lock.sh`、`watcher_standdown.py`。`manifest_scan.py` 另檢查投放的檔有沒有引用不投放的文件（issues/427）。`static_scan.py [根目錄]` 一次檢查連結、MANIFEST、文件指名的工具與設定引用、工具角色與佈局（四類 `links`／`manifest`／`tool_refs`／`layout`），有違規就非零 exit（issues/779）

`lib/legs_tsv.py` 提供 `legs_path(repo)`、`rows(path)` 與 frozen `Row`，供 Python 工具共用持久 leg log 的路徑與解析；`rows(path, first=True)` 保留舊讀取端遇到重複 key 時取第一個值的行為。
