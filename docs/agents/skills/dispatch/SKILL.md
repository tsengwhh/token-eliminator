---
name: dispatch
description: 派工——派 PUSH 棒（push_one.sh 的 exit 碼、併發與預算）、選 --agent／--model、走快車道（subagent 當場做）、選臨時 subagent 類型與模型、或要指定 session 角色（SESSION_ROLE）時用。
---

# 派工

規則書（CLAUDE.md）只留每一節的一行結論；這裡是派工那一刻才需要的細節。完整的參數表在
[`.protocol/docs/agents/decider-role.md`](../../decider-role.md)。

## PUSH 棒：`push_one.sh`

```bash
./.protocol/tools/push_one.sh <票檔> implement --agent claude|codex
./.protocol/tools/push_one.sh <票檔> review    --agent claude|codex
```

- **`push_one.sh` 會立刻回傳 run id，棒在背景獨立執行，關掉 session 不影響它；要同步看輸出用 `--foreground`。**拒派（exit 2/3/5/9…）仍同步回傳原本的 exit 碼。
- PUSH 棒的測試範圍、等待迴圈與程序 pattern 被 `push_suite_guard.sh` 拒絕時，依 [`integration.md`](../../integration.md)〈PUSH 棒的測試與等待守衛〉調整指令。
- **併發上限預設 3**（`CLAUDE_PUSH_MAX_CONCURRENT` 可覆寫），超過 `exit 3`。
- `exit 5`：implement 票缺前提查證標題；標題格式與路由時的共用閘門見 [open-ticket](../open-ticket/SKILL.md) 步驟 3。
- `exit 9`：明給的 `--agent` 與票頭 `Agent:` 不符；明說要覆寫用 `--override-agent`。
- **driver 收到 exit 5／9**：把票交回 `needs-triage / decider`，保留 `Stage:`，票尾附「派工被拒」與原因並提交；其他非零 exit 照舊只印 log。手派只回傳拒絕碼，不會自動改票。裁決端讀拒絕原因後，依 `decide` 裁定補查證、修正標題或 Agent／明示覆寫，再路由；不要原樣重派。
- `exit 10`：權重選擇沒有可用的 agent；stderr 列出排除理由，明說要指定用 `--agent claude|codex`。
- `exit 2`：同一票同一階段已經有人在跑。
- `exit 4`：這一票這一階段撞牆 `max_leg_hits` 次——要放它走，把票的 `Hits:` 改成 `0`，或明說加 `--override-hits`。
- 一棒 Claude 的預算上限 $6、牆鐘上限 1800 秒；Codex 同樣 1800 秒（agy 900 秒）。Claude transcript／Codex 輸出 11 分鐘沒長就收掉；20 分鐘沒 commit 只通知、不砍棒，新 commit 會重置通知。撞牆鐘、停滯和撞預算一樣算進停損。小步 commit，被收掉時下一棒才接得上。**排隊等 verify 鎖的時間也算在裡面。**環境變數與看板訊號見 [tools.md](../../tools.md#push-棒的牆鐘與進度監看)。
- 鏈的續棒不受上限限制。
- driver（`--watch`／`--dispatch-ready`）先救只有 started、沒有 finished 且無人持鎖、票頭 `Owner: push` 且 `Stage:` 仍等於原棒階段的 candidates，再將 ready 與 unclaimed（needs-review）合併排序派工。救援與合併佇列共用容量與 Touches 排斥；candidate 達 `max_leg_hits` 就路由 decider，否則非同步重跑原階段，branch 存在才用 `CLAUDE_PUSH_PREVIOUS_BRANCH` 交接。即使 branch 已有 hand-off commit，仍由下一棒接續，watch 不另做 integrate。`--run-one` 維持同步。
- ready 與 review 合併排序：依 `Priority:` 高→中→低，認不出來當中；同級 review 先於 implement，再照票路徑排序。ready 票的 `After:` 指名的票落地（needs-review／needs-close／resolved）之前不派（看板「等 N 落地」）。
- `Touches:` 和在飛的棒重疊的票，`push_driver` 先不派（看板「撞到 …」），那一棒放鎖後下一輪自動派——**不要手動把它停成 `parked` 等人放行。**
- **trunk 紅時**：救援、ready 與 review 續棒共用的 `Red:` 篩選及其他派工條件見 [`integration.md`](../../integration.md)〈自動派工〉；開修紅票照 [trunk-red](../trunk-red/SKILL.md)。

## 派工參數

- `--agent` 由使用者指定時照指定；手動 `push_one.sh` 沒給時讀票頭，票頭也空著時用 `push_agent_weights`，與 driver 相同；要先看會選到誰與理由，加 `--dry-run`。driver 在票頭 `Agent:` 空著時先繼承同票上一棒，否則由 `push_agent_weights` 依權重與額度選（`.protocol/tools/agent_pick.py`）。選到的 agent 停派中或額度低於 `decider_min_quota_percent` 時，driver 這一棒改派 `push_agent_weights` 裡下一個有額度的；票頭不改。手動 `push_one.sh --agent X` 照指定，不改派。
- `--model` 按階段與票頭 `Level:` 自動給值；**Fable 不派任何一棒**。
- 成本或牆鐘逼近上限就是票太大：下次切小，不要調高預算。
- **壓力重現的負載上限（使用者裁示 2026-11-15）**：實作棒或審票棒為重現負載下的 flake 而人為製造負載時，pytest `-n` 的 worker 數加上人造負載行程（`while True` 之類）的總數**不超過 `$(nproc)`**，整段指令的 `timeout` **不超過 600 秒**。審票棒重現時也照這個上限，不要比實作棒跑得更久。依據：524 的實作棒（`-n 8` + 忙迴圈，890 秒）與審票棒（1490 秒）在 6 核機器上把 load 推到 13，佔住使用者要做 core 更新的 CPU。
- 改全 repo 字樣的票，覆蓋測試會接近全套：PUSH 棒只跑新加的測試，加上 grep 舊字串命中的測試檔（上限 30 個檔，`tests/conftest.py` 會擋），其餘交給 `trunk_verify.sh`；這種票不必為此切小。

## 快車道（subagent，不派棒）

- **判準**：票已有 Decision、「明確不要做的」、突變驗收。
- **只限當前對話當場做**：開票與派 subagent 在同一個 turn，期間 `Owner: decider`（`push_driver` 只派 `push`）。
  不是當場做就寫 `Owner: push`——裁決 headless 之後沒有人接 `ready-for-agent`／`decider`（看板標「快車道沒人接」）。
- 派 subagent 用 `subagent_type: build-to-spec`（Sonnet；規格已完整正是它的定義）。
- subagent 只跑覆蓋那段碼的測試檔，不跑 `make verify`；全套由 `trunk_verify.sh` 在合併後於背景跑。
- 使用者在旁時：自己重跑一發突變後直接關，關票段寫明「審的人不是獨立棒」（skill `close-ticket`）。
- 工具：`.protocol/tools/subagent_brief.sh`（給 subagent 的提示詞）；併回走 [integration.md](../../integration.md) 的 `integrate.sh --post-merge`。
- 開工作樹用 `./.protocol/tools/new_worktree.sh fix-<票號> --branch`；建樹與重啟服務被無主分支守衛拒絕時，依 [tools.md](../../tools.md) 的建樹／服務說明處理。

## 臨時 subagent（不是票）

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
