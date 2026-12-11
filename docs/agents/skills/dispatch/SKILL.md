---
name: dispatch
description: 派工——派 PUSH 棒（push_one.sh 的 exit 碼、併發與預算）、選 --agent／--model、選臨時 subagent 類型與模型、或要指定 session 角色（SESSION_ROLE）時用。
---

# 派工

規則書（CLAUDE.md）只留每一節的一行結論；這裡是派工那一刻才需要的細節。完整的參數表在
[`.protocol/docs/agents/decider-role.md`](../../decider-role.md)。

## PUSH 棒：`push_one.sh`

```bash
./.protocol/tools/push_one.sh <票檔> implement --agent claude|codex|agy
./.protocol/tools/push_one.sh <票檔> review    --agent claude|codex|agy
```

四階段薄 prompt 各指向統一角色契約（`.protocol/docs/agents/roles/<stage>.md`）：implement → [implement](../../roles/implement.md)、review → [review](../../roles/review.md)（引用 [review-ticket](../review-ticket/SKILL.md)）、close → [close](../../roles/close.md)（引用 [close-ticket](../close-ticket/SKILL.md)）、triage → [triage](../../roles/triage.md)。調整階段流程時改對應契約或 skill；動態執行參數與共用安全邊界留在 `push_one.sh`，Fast Track 仍依 [work-ticket](../work-ticket/SKILL.md)。PUSH `close` 在 linked worktree 的重現與落地覆寫步驟寫在 [close 角色契約](../../roles/close.md)；關票判準仍依 `close-ticket`，主樹用法與只重現用法見 [工具索引](../../tools.md)。

- **`push_one.sh` 會立刻回傳 run id，棒在背景獨立執行，關掉 session 不影響它；要同步看輸出用 `--foreground`。**拒派（exit 2/3/5/9…）仍同步回傳原本的 exit 碼。agent 子行程自己的非零 exit 若撞上這些保留碼（2–6、9–11），改以 exit 12 回報，原碼留在 legs.tsv（issues/660）。
- PUSH 棒的測試範圍、等待迴圈與程序 pattern 被 `push_suite_guard.sh` 拒絕時，依 [`integration.md`](../../integration.md)〈PUSH 棒的測試與等待守衛〉調整指令。
- **併發上限預設 3**（`CLAUDE_PUSH_MAX_CONCURRENT` 可覆寫），超過 `exit 3`。
- `exit 5`：implement 票缺前提查證標題；標題格式與路由時的共用閘門見 [open-ticket](../open-ticket/SKILL.md) 步驟 4。
- `exit 9`：明給的 `--agent` 與票頭 `Agent:` 不符；明說要覆寫用 `--override-agent`。
- **driver 收到 exit 5／9**：把票交回 `needs-triage / decider`，保留 `Stage:`，票尾附「派工被拒」與原因並提交；其他非零 exit 照舊只印 log。手派只回傳拒絕碼，不會自動改票。裁決端讀拒絕原因後，依 `decide` 裁定補查證、修正標題或 Agent／明示覆寫，再路由；不要原樣重派。
- `exit 10`：當前階段沒有可用 agent 或政策拒派；保留票等待，stderr 列出理由。人工 `--agent` 只授權當前階段越池，仍受配置錯誤、停派與額度檢查。
- `exit 2`：同一票同一階段已經有人在跑，或該階段角色契約不存在／不可讀。依 stderr 區分；缺契約時先修復協定投放或檔案可讀性，再派工，不略過檢查。契約由 core root 解析，`--dry-run` 也會檢查，失敗時不啟動 runner。
- `exit 11`：driver 派出的首棒 implement，在拿到鎖後重讀 master 上的 `Owner:` 已不是 `push`（票被 `take_ticket.sh` 領走）；不跑 agent、不寫 started record。手派與續棒不檢查。
- `exit 4`：這一票這一階段撞牆 `max_leg_hits` 次——要放它走，把票的 `Hits:` 改成 `0`，或明說加 `--override-hits`。
- 一棒 Claude 的預算上限 $6、牆鐘上限 1800 秒；Codex、agy 各 1800 秒，可由 [protocol-config.md](../../protocol-config.md) 的 `agent_wall_clock_seconds` 設定（非法值拒絕派工）。三家預設都是 660 秒（11 分鐘）沒動靜就收掉（Claude transcript／Codex 輸出／agy `--log-file`），可由同檔 `agent_stall_seconds` 各 agent 設定（非法值拒絕派工）；20 分鐘沒 commit 只通知、不砍棒，新 commit 會重置通知。牆鐘是兜底（一直在動卻沒進展、codex／agy 沒有美元預算）。撞牆鐘、停滯和撞預算一樣算進停損。小步 commit，被收掉時下一棒才接得上；停滯或牆鐘收掉時，工作樹改動會自動提交成 `wip(killed):`（不含 `.scratch/`）。**排隊等 verify 鎖的時間也算在裡面。**環境變數與看板訊號見 [tools.md](../../tools.md#push-棒的牆鐘與進度監看)。
- 鏈的續棒不受上限限制。
- driver（`--watch`／`--dispatch-ready`）救援只有 started、沒有 finished 且無人持鎖、票頭 `Owner: push` 且 `Stage:` 仍等於原棒階段的 candidates，再將 ready 與 unclaimed（needs-review）合併排序派工。救援與合併佇列共用容量與 `touches_mode` 限制；candidate 達 `max_leg_hits` 就路由 decider，否則非同步重跑原階段，branch 存在才用 `CLAUDE_PUSH_PREVIOUS_BRANCH` 交接。即使 branch 已有 hand-off commit，仍由下一棒接續，watch 不另做 integrate。`--run-one` 維持同步。
- L1 實作棒完成後直送 `needs-close / decider / close`、不派審票棒，關票端重跑 Resolution 的突變；Touches 命中例外清單（`.protocol/tools/lib/review_policy.py`），或票頭 `Level`／估算等級（`ticket_level.estimate`）非 L1 的票仍須審票棒，`close_reproduced.py` 會拒絕。
- ready 與 review 合併排序：先 `Red:` 票，再 `Blocker:` 票，最後其他票；各組內依 `Priority:` 高→中→低，認不出來當中，同級 review 先於 implement，再照票路徑排序。任何階段的 `After:` 都要等指名的票落地才派（看板「等 N 落地」）。
- `push_driver` 第一輪依序處理救援與 ready/review 合併佇列，優先選與在飛及本輪已選票完全不重疊的候選；再依 `touches_mode` 決定是否用重疊候選補空槽，同輪仍先救援。模式、上限與啟動器限制見 [protocol-config.md](../../protocol-config.md) 的 `touches_mode`。`After:` 與空 `Touches:` 在救援、implement、review 都硬擋。因重疊暫緩的票留給下一輪重試，**不要手動停成 `parked` 等人放行。**
- **trunk 紅時**：救援、ready 與 review 續棒共用的 `Red:` 篩選及其他派工條件見 [`integration.md`](../../integration.md)〈自動派工〉；開修紅票照 [trunk-red](../trunk-red/SKILL.md)。
- **主機健康守門**：`push_driver` 派工前會檢查主機 `load1m / nproc` 遲滯暫緩與跨票連續撞牆鐘熔斷，任一觸發時同時擋住救援與一般待派票並發去重告警（附 top 5 CPU `comm`）。高負載在負載回落至恢復門檻以下後自動解除；熔斷不自動恢復，須執行 `./.protocol/tools/push_driver.py --reset-health-breaker` 或冷重啟 `push_driver`（源碼熱重載不清除）。開關與門檻見 [protocol-config.md](../../protocol-config.md)（`host_health_guard_enabled`、`host_load_*`、`wall_clock_breaker_limit`），旗標與狀態檔位置見 [tools.md](../../tools.md#自動派工)。

## 派工參數

本機調整權重、模型、強度或逾時前，先查 [本機操作參數覆寫](../../protocol-config.md#本機操作參數覆寫) 的白名單；可覆寫的鍵放主樹 `.protocol.local.json`，其餘仍放 `.protocol.json`。派工讀取兩層合併後的有效設定；檢查錯誤或舊鍵衝突時也要查兩檔。

- `--agent` 由使用者指定時照指定；手動 `push_one.sh` 沒給時讀票頭，票頭也空著時明傳當前 stage 給選派器；implement/review 用各自政策，close/triage 委派 decider 選派器；要先看會選到誰、理由與模型／強度，加 `--dry-run`。driver 的 `implement` 在票頭 `Agent:` 空著時先繼承仍在 implement 正權重池的同票上一棒，否則自動選派。
- 自動選派按最近 20 棒的赤字與剩餘額度加權；階段權重、未知額度與設定格式見 [protocol-config.md](../../protocol-config.md) 的 `implement_agent_weights`（相容別名 `push_agent_weights`）、`review_agent_weights`、`review_cross_agent`。預覽審核選派用 `./.protocol/tools/agent_pick.py --stage review --exclude <實作端 agent> --json`。
- 票頭 `Agent:` 空著時，實作交棒 `review` 與 driver 接手斷鏈審核都重選，軟排除實作端；driver 取最近一次 `implement` 的 agent，沒有才取最近一棒。其他候選皆不合格時仍可選回實作端；`review_cross_agent=false` 時忽略排除。票頭指定優先，救援同一棒仍沿用原 agent；兩者啟動前都須通過當前階段政策。
- 交棒審核重選失敗時停止交棒、保留票等待；換 agent 時自動清空 `MODEL`／`EFFORT`，由新 agent 的預設值接手。退回 `implement` 的原 agent 仍須通過當前政策。人工越池與 `--override-agent` 不傳到下一階段。各家共用此規則，agy 也可審核。
- 選到的 agent 停派中或額度低於 [`agent_min_quota_percent`](../../protocol-config.md) 時，driver 這一棒只在當前階段的正權重池內改派下一個有額度的；agy 先依下列雙池備援規則判定可用性。票頭固定 Agent 不合格時等待、不默換。手動 `push_one.sh --agent X` 照指定但仍檢查配置、pause、quota；CLI／票頭衝突需 `--override-agent`。driver／chain 透過 `PROTOCOL_PUSH_AGENT_SOURCE` 傳遞自動來源，其內部 `--agent` 沒有人工越池權限；啟動前重讀政策，不殺已啟動棒。
- agy 的 Gemini 池不足（或缺池）、第三方池達額度門檻時，driver 對未指定票頭 `Model:` 的 implement 棒（含救援）自動附加備援 `--model`；自動選派的有效權重也改用第三方池剩餘量。設定、預設模型與停用方式見 [protocol-config.md](../../protocol-config.md) 的 `agy_fallback_model`；review 與裁決端不啟用備援。手派要使用第三方池時，明給 `--agent agy --model <備援模型>`，`push_one.sh` 不會自動切模型；實際撞額度停派仍共用 agy 停派狀態。
- 未明給 `--model`／`--effort` 時，可在 `.protocol.json` 覆寫預設：字串或按票頭 `Level:` 分派的物件用於 Claude 模型（`claude_implement_model`、`claude_review_model`）、agy 實作模型（`agy_implement_model`）、codex 實作強度（`codex_implement_effort`）；Claude 實作與審核強度則依有效模型族自動帶內建預設，可用按模型族分派的 `claude_effort` 覆寫（皆只影響對應階段，不影響 `close`／`triage` 或裁決端）。優先順序、合法值與讀取失敗處理見 [protocol-config.md](../../protocol-config.md)；**Fable 不派任何一棒**。
- 成本或牆鐘逼近上限就是票太大：下次切小，不要調高預算。
- **壓力重現的負載上限（使用者裁示 2026-11-15）**：實作棒或審票棒為重現負載下的 flake 而人為製造負載時，pytest `-n` 的 worker 數加上人造負載行程（`while True` 之類）的總數**不超過 `$(nproc)`**，整段指令的 `timeout` **不超過 600 秒**。審票棒重現時也照這個上限，不要比實作棒跑得更久。依據：524 的實作棒（`-n 8` + 忙迴圈，890 秒）與審票棒（1490 秒）在 6 核機器上把 load 推到 13，佔住使用者要做 core 更新的 CPU。
- 改全 repo 字樣的票，覆蓋測試會接近全套：PUSH 棒只跑新加的測試，加上 grep 舊字串命中的測試檔（上限 30 個檔，`tests/conftest.py` 會擋），其餘交給 `trunk_verify.sh`；這種票不必為此切小。

## 互動 session 做票

快車道（subagent 當場做、不派棒）：見 [work-ticket](../work-ticket/SKILL.md)。

## 臨時 subagent（不是票）

能力型角色、session 角色、PUSH stage 與 CLI vendor 的區別見 [角色四維詞彙](../../vocabulary.md#角色相關四個概念不要混用)。能力型角色檔只留角色特有紀律，通用約束指向規則書與對應 skill。

- 只找位置（「哪裡用到 X」）→ `scout`；決定已做完、只剩打字 → `chore`；規格已有的實作 → `build-to-spec`。
- 都不合用才 `general-purpose`，並帶 `model: "sonnet"`——不帶就繼承主迴圈的模型。
- 寫票規格、裁決、審票不降，留在主迴圈的模型。

## session 角色

decider 是先到先得的單例（`session_role.py --claim-decider`，開場時宣告）；`decider_loop` 在跑時，
沒有明示的 session 一律是 implementer，也不宣告租約。要顯式指定：

```bash
SESSION_ROLE=implementer claude    # 不管有沒有人持有 decider，這個 session 就是 implementer
SESSION_ROLE=decider     claude    # 顯式換手：一律覆寫，搶走活著的持有者會印警告
```

- 角色不影響那個 session 開票、跑 PUSH、當編排器。
- **不要寫進 `.claude/settings.json` 的 `env`**——那會套到每一個 session。
- 明示（`SESSION_ROLE=decider`，或面板名字含「裁決」）是例外的逃生口，不是常態。
