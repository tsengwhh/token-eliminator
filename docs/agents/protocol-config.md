# 協定設定：repo 設定與本機覆寫

這份設定檔來自 `session-workflow/issues/94`。當初把這套協定裝進第二個 repo（一個 Godot 專案）時，
**改了 7 支工具的原始碼**。這 7 處沒有一處是因為「那個 repo 需要不同的行為」，
全都只是「那個 repo 裡的名字不一樣」。結果那份拷貝就再也 diff 不回上游了。

現在那 7 處都改成讀 `.protocol/tools/lib/protocol_config.py`，再由它去讀 repo 根目錄的 `.protocol.json`。
本機調參使用 [本機操作參數覆寫](#本機操作參數覆寫) 的 `.protocol.local.json`；工具讀取兩層合併後的有效設定。
**所以 `tools/` 可以整個直接覆蓋**：同步不再需要比對改過哪幾行，蓋過去就好。

**本 repo 沒有這個檔案，這是刻意的。** 它走預設值，預設值才會每天都被執行到。
沒有人在跑的預設值，壞了也不會有人發現。

> **升級提醒（既有消費者）**：既有消費者（包含 `FTP-trainning`）升級到此版協定前，須先於各自的 `.protocol.json` 補齊 `document_exemptions`、`protected_paths`、`protected_paths_reason`、`product_features`、`worktree_links`、`domain_doc_note`——因這些鍵的內建預設已改為協定中性值。

## 為什麼是 JSON，為什麼在根目錄

- **用 JSON 而不是 TOML**：這些工具是用裸的 `python3` 跑的（hook 刻意不用 `.venv`，
  理由見 `pipeline_guard.sh`），所以直譯器版本是機器上裝什麼就是什麼。`tomllib` 要 3.11 以上，
  `json` 則一直都在。TOML 多給的只是註解；而消費者只要編輯七個值，用不著註解到
  值得冒「守衛安靜地沒載入」的風險。**這份文件就是那些註解。**
- **放在根目錄、檔名用點開頭**：它是協定要讀的基礎設施，不是每天有人在編輯的文件，
  所以放在 `.worktreeinclude` 旁邊，而不是 `docs/` 裡。
- **找不到檔案不算錯誤，也不印警告**：本 repo 每次執行都會走這條路徑，
  每次都印的警告，等於沒有警告。

## 鍵用協定的詞，不用領域的詞

鍵名應該讓人讀出「這個協定需要知道什麼」，而不是「上游那個 repo 長什麼樣子」。
所以叫 `protected_paths` 而不叫 `database`，叫 `document_exemptions` 而不叫 `coach_files`。

| 鍵 | 誰讀它 | 意思 | 本 repo 的預設 |
|---|---|---|---|
| `implement_agent_weights` | `protocol_config.py`、`agent_pick.py` | 實作角色權重；已知 agent（codex、claude、agy）的非負整數，0 停用；明給非法值拒絕派工。與舊鍵同值可接受、異值拒絕 | `{"codex": 1, "claude": 1}` |
| `push_agent_weights` | `protocol_config.py`、`agent_pick.py` | `implement_agent_weights` 的相容別名；只有舊鍵時沿用其值，新舊異值拒絕實作及沿用它的 review 派工 | `{"codex": 1, "claude": 1}` |
| `claude_implement_model` | `push_one.sh` | Claude 實作棒的預設模型覆寫；接受字串，或按票頭 `Level:` 分派的物件（如 `{"L1": "sonnet", "L2": "opus", "default": "sonnet"}`；`Level` 不分大小寫，未命中走 `default`，再沒有就走原有預設）。值為 `sonnet`／`opus`／`haiku`／`fable` 或 `claude-*`。優先順序：`--model` → 票頭 `Model:` → 此鍵 → 原有預設；不影響其他階段或 agent。非法值、物件內非字串值或讀取失敗會拒絕派工 | 留空／未設走原預設：`L0/L1` 為 `claude-haiku-5-5`，其餘 `sonnet` |
| `agy_implement_model` | `push_one.sh` | agy 實作棒的模型；接受字串或按票頭 `Level:` 分派的物件（格式同 `claude_implement_model`）。值須為 `gemini-*`／`gpt-oss-*`／`claude-opus-5-5-*`／`claude-sonnet-5-5-*`。優先順序：`--model` → 票頭 `Model:` → 此鍵 → 原有預設 `gemini-4-neon-medium`；只影響 `implement`，不影響 review、裁決端或 `agy_fallback_model`。非法值或讀取失敗會拒絕派工 | 留空／未設走原預設 `gemini-4-neon-medium` |
| `codex_implement_effort` | `push_one.sh` | codex 實作棒的 reasoning effort；接受字串或按票頭 `Level:` 分派的物件（格式同 `claude_implement_model`）。優先順序：`--effort` → 此鍵 → 不帶（交給 codex 設定）；值與 `--effort` 走同一條 `codex_catalog.py` 檢查，只影響 `implement`。非法值或讀取失敗會拒絕派工 | 留空／未設不帶 effort |
| `claude_review_model` | `push_one.sh` | Claude 審核棒（只有 `review` 階段）的預設模型覆寫；接受字串或按票頭 `Level:` 分派的物件（格式同 `claude_implement_model`）。優先順序：`--model` → 此鍵 → 預設 `opus`；票頭 `Model:` 不影響審核棒（`issues/236`），不影響 `close`／`triage` 或其他 agent。非法值、物件內非字串值或讀取失敗會拒絕派工 | 留空／未設走原預設 `opus` |
| `claude_effort` | `push_one.sh` | Claude 實作與審核棒（`implement`／`review`）依有效模型族決定的 `--effort` 覆寫；物件，鍵為模型族 `opus`／`sonnet`／`haiku`，值為 `low`／`medium`／`high`／`xhigh`／`max`。優先順序：`--effort` → 此鍵 → 內建預設；判不出的模型族（如 `fable`）不帶 `--effort`。非法值拒絕派工 | `{"opus": "medium", "sonnet": "low", "haiku": "low"}` |
| `agent_wall_clock_seconds` | `push_one.sh` | 各 agent 棒的牆鐘上限（秒）；物件，鍵只能是 `claude`／`codex`／`agy`，值為正整數。優先順序：該 agent 的環境變數（見 tools.md）→ 此鍵 → 內建預設；非法值（未知鍵、非正整數、非物件）拒絕派工，即使非法的是別的 agent | `{"claude": 1800, "codex": 1800, "agy": 1800}` |
| `agent_stall_seconds` | `push_one.sh` | 各 agent 棒的停滯門檻（秒）；物件，鍵只能是 `claude`／`codex`／`agy`，值為正整數。優先順序：`CLAUDE_PUSH_STALL_SECONDS` → 此鍵 → 內建預設；非法值（未知鍵、非正整數、非物件）拒絕派工，即使非法的是別的 agent。注意：`claude` 低於 `BASH_MAX_TIMEOUT_MS`/1000 + 60 會誤砍長 Bash 呼叫（見 `docs/refs/2026-12-10-wall-idle-convergence.md`） | `{"claude": 660, "codex": 660, "agy": 660}` |
| `host_health_guard_enabled` | `push_driver.py`、`host_health.py` | 主機健康守門總開關（`issues/776`）：高負載暫緩與連續撞牆鐘熔斷；`false` 時兩者都不擋 | `true` |
| `host_load_pause_ratio` | `host_health.py` | `load1m / nproc` 達此值即暫緩派工；須 `> 0`，與 `host_load_resume_ratio` 配對非法時整對退回預設 | `0.85` |
| `host_load_resume_ratio` | `host_health.py` | 暫緩中 `load1m / nproc` 降到此值以下才恢復（遲滯）；須 `>= 0` 且 `< host_load_pause_ratio` | `0.60` |
| `host_load_alert_seconds` | `host_health.py` | 暫緩且無已知工作（無在飛棒、`trunk_verify` 沒在跑）持續滿此秒數，發一次不明高負載告警；須 `>= 0` | `120.0` |
| `wall_clock_breaker_limit` | `host_health.py` | 跨票連續牆鐘超時達此次數即熔斷派工，不自動恢復（`push_driver.py --reset-health-breaker` 或重啟 push_driver 解除）；`<= 0` 關閉 | `2` |
| `level_modules` | `ticket_level.py` | `Touches:` 路徑如何歸到模組與語言（唯讀等級估算，`issues/682`）：物件，鍵是路徑前綴或 glob，值 `{"module": "名稱", "lang": "語言"}`；沒命中的路徑用預設切法（程式路徑前兩段，依副檔名分語言） | `{}` <!-- default: {} --> |
| `level_thresholds` | `ticket_level.py` | 唯讀等級估算的門檻覆寫：物件，只寫要改的鍵（`l4_mod`、`l4_lang`、`l4_acceptance`、`l4_mutations`、`l3_mod`、`l3_acceptance`、`l3_mutations`、`l1_files`、`l1_acceptance`、`l1_mutations`）。估算在派工前只印警告、不阻擋派工；無 Review 的 L1 直送關票由 `close_reproduced.py` 驗票頭與估算皆須為 L1 | `{}`（空物件＝全用 `ticket_level.py` 的 `DEFAULT_THRESHOLDS`）<!-- default: {} --> |
| `agy_fallback_model` | `agent_pick.py`、`push_driver.py` | agy Gemini 額度不足時 implement 棒使用的第三方池模型；空字串關閉。review、裁決端與票頭指定 Model 的棒不啟用。 | `"claude-sonnet-5-5-medium"` |
| `review_agent_weights` | `agent_pick.py` | `review` 階段專用權重（非負整數）；缺省或空物件 `{}` 沿用有效 implement 政策，非空物件不回退 implement 池 | `{}` |
| `review_cross_agent` | `agent_pick.py` | 布林值。`review` 選派時是否軟排除實作端 agent（其他家皆不可用時仍會退回實作端，不因此卡票） | `true` |
| `audit_interval_days` | `decider_loop.py` | 定期協定健康檢核間隔（整數天數）；0 或負數停用，trunk 綠且收件匣空時排一般車道回合，報告存於 `.scratch/session-workflow/audits/` | `7` |
| `decider_max_turns_per_hour` | `decider_loop.py` | 裁決端滑動 60 分鐘內最多可啟動的模型回合數；達上限時新回合延後並通知一次，視窗滑過自動恢復；必須是正整數；0 或負數視為設定錯誤，退回預設並在 log 印一次。計數與延後通知見 [tools.md](tools.md#裁決回合上限與延後通知) | `20` |
| `decider_agent_weights` | `decider_select.py` | 裁決端 agent 權重，格式與驗證同 `implement_agent_weights`；依最近 20 次 decider-turn 的赤字 × 剩餘額度選派，額度未知者排除；空物件 `{}` 與其他非法值一律拒派，全 0 為合法停用 | `{"codex": 1, "claude": 1}` |
| `agent_min_quota_percent` | `decider_select.py`、`agent_pick.py`、`push_driver.py` | 裁決、實作與審核共用的 5h 與週額度剩餘百分比下限；新鍵存在時優先（含 `0`），`null` 使用預設值 | `1` |
| `decider_min_quota_percent` | `protocol_config.py` | 舊名相容別名；僅在 `agent_min_quota_percent` 不存在時使用 | `1` |
| `protected_paths` | `kill_guard.py` | 在 Bash 層絕對不能被寫入或移除的檔名。**比對的是 basename，不是路徑**：`["saves"]` 擋得住 `rm -rf saves`，**卻擋不住 `rm -f saves/world.dat`**。想保護某個目錄底下的個別檔案，這個鍵做不到 | `[]` |
| `protected_paths_reason` | `kill_guard.py` | 擋下寫入時印給人看的整段訊息，裡面有 `{form}` 佔位符，會填入命中的那個寫入形式；只覆寫 `protected_paths` 而未覆寫此鍵時會印出提醒，建議一併寫成符合本 repo 的拒絕理由 | 中性預設拒絕訊息 <!-- default: "這個指令會寫入受保護路徑，已擋下（.protocol/tools/hooks/kill_guard.py）：{form}\n\n此路徑在 .protocol.json 的 protected_paths 清單中，禁止在除錯、手動驗證或臨時腳本裡直接寫入或刪除。\n若需測試，請先複製到臨時位置操作；真的需要修改時，請由使用者在自己的終端機執行。" --> |
| `document_exemptions` | `needs_reverify.sh`、`unmerged_work.py`、`agent_scorecard.py` | 改動這些路徑**不會**改變 `make verify` 的結論，所以不必重跑、不算未合併的工作，計分卡也不計入越界。**結尾有 `/` 的是前綴比對，沒有的是比對整個路徑** | `.scratch/`、`docs/`、`CLAUDE.md` <!-- default: [".scratch/","docs/","CLAUDE.md"] --> |
| `protocol_features` | `board.py` | `.scratch/` 底下哪些 feature 目錄算是「維護協定本身」 | `session-workflow`、`push-lifecycle`、`two-clients` <!-- default: ["session-workflow","push-lifecycle","two-clients"] --> |
| `product_features` | `board.py` | 另一半的清單。**兩份清單都沒列到的目錄會被印出來**，因為漏算的目錄會安靜地把比例往下拉 | `[]` |
| `verify_prefilter_words` | `pipeline_guard.sh` | **只影響便宜的前置過濾**：指令裡出現這些字，才值得 spawn python 去判斷。**它不影響閘門認得哪些指令**，那是下一列的事（`issues/142`） | `verify`、`test-backend`、`merge`、`pytest`、`npm`、三支工具名 <!-- default: ["verify","test-backend","merge","pytest","npm","needs_reverify","close_ticket","push_one"] --> |
| `exit_code_commands` | `pipeline_guard.py` | **以 exit code 為答案的指令**。判斷看的是指令所在的位置，不是字有沒有出現，所以 `rg pytest tools/ \| head` 會放行。有兩個保留鍵：`bare`（指令本身，例如 `pytest`）和 `scripts`（腳本名）；**其他每個鍵都是指令名，值是它的子指令**（例如 `make` → `verify`） | `make: verify/test-backend`、`git: merge`、`npm: test`、`bare: pytest`、`scripts:` 三支工具名 <!-- default: {"make":["verify","test-backend"],"git":["merge"],"npm":["test"],"bare":["pytest"],"scripts":["needs_reverify.sh","close_ticket.sh","push_one.sh"]} --> |
| `worktree_links` | `new_worktree.sh` | 新 worktree 要從主樹借用哪些被 gitignore 的路徑，以及**借不到時會怎樣**（這句話會印給人看） | `.venv` |
| `domain_doc_note` | `session_start_brief.sh` | 開場時對 decider 說的那一句話：領域規則書在哪裡、什麼時候才需要讀 | 空字串（不印領域提示句） |
| `trunk_flake_rerun` | `trunk_verify.sh` | 紅的測試單跑指令前綴；**同時用於 flake 確認（仍限 1–20 條）、二分（只跑紅的節點）與「已知紅的新 tip」（不跑全套）**。後兩者上限為 `RED_NODES_MAX`（200，可用環境變數 `TRUNK_RED_NODES_MAX` 覆寫），單跑逾時（exit 124）回全套，二分當步以全套重判、後續各步也跑全套（`issues/581`）；設 `off` 三者都回到全套。已知代價：紅燈期間另一個 commit 帶進的新紅，要等原本紅的節點轉綠後那次全套才會發現 | `env -u PYTEST_ADDOPTS .venv/bin/python -m pytest -q -p no:xdist` |
| `premerge_fast_checks` | `integrate.sh --post-merge` | 字串清單，每一條是一行 shell 指令。在 worktree 裡 merge master 之後、`--ff-only` 之前執行（輸掉 race 重試時也會再跑一次）。**只要有一條失敗，就 exit 12、master 不動，並印出是哪一條。** 這裡放**秒級**的靜態檢查（lint、typecheck），不要放全套測試（`issues/237`）；全套仍由合併後的驗證者跑 | 無（空清單，行為不變） |
| `premerge_related_tests` | `integrate.sh --post-merge` | 布林值。設成 `true` 時，會在 `--ff-only` 之前用 `related_tests.py` 找出「有提到被改模組的測試」和新增檔案相關的盤點型測試，扣掉呼叫端指令裡已經包含的檔案，再到 worktree 裡跑；紅了先把失敗節點單跑確認（1–20 條、3 次皆綠記為 flake 並繼續，見 `integration.md`〈不變的規則〉），仍紅就 exit 12、master 不動。worktree 裡沒有 `tests/` 或 `.venv/bin/python` 時直接略過。設成 `false` 則整段略過（`issues/278`） | `true` <!-- default: true --> |
| `push_pytest_addopts` | `push_one.sh`、`integrate.sh` | 字串。PUSH 棒的環境會加進 `PYTEST_ADDOPTS`（保留呼叫端既有的值），讓棒手跑的多檔 pytest 平行。**只在 `.venv` 能 `import xdist` 時才設**。設 `""` 關掉。棒裡帶 `-p no:xdist` 的 pytest（含測試起的 pytest 子行程）要先 `env -u PYTEST_ADDOPTS`，否則 `-n` 無法辨識。同時管 PUSH 棒與 `integrate.sh` 的相關測試（一個參數，`.protocol/tools/lib/pytest_par.sh`；環境變數 `PROTOCOL_CPU_COUNT` 可取代偵測到的核心數）：棒與 trunk 驗證者共用這台機器，所以預設不吃滿核心。不影響 `Makefile`、trunk 驗證者 | `-n max(1, 核心數//3)` |
| `max_concurrent` | `push_one.sh` | PUSH 同時最多可以有幾棒在飛（`issues/91`）。**這個數字不是從任何消費者的 `make verify` 秒數推算出來的**（`issues/149`：舊的推導用錯了秒數，改正後才發現這個現象根本量不到）。它保護的是這台機器的負載，以及同時跑 N 棒的 API 成本。`CLAUDE_PUSH_MAX_CONCURRENT` 永遠優先於這個鍵 | `3` |
| `max_landed_legs` | `board.py` | 一張票最多允許併回幾棒（`issues/152`）。**這個值是人挑的，沿用改制前的舊數字，沒有重新推導** | `6` |
| `max_leg_hits` | `board.py`、`push_one.sh`（手動派工同一個判準，`exit 4`） | 一張票最多允許幾棒撞牆（沒有併回）（`issues/152`；門檻是依 `issues/176` 的回測改的）。**這個值是人挑的**：只撞牆一次的四張票平均花 $11.7，全都在界限內結案；連續撞兩次才是訊號（`170` 撞了五次、`166` 撞了三次，門檻設 2 會分別在第 3 棒攔下，約省下 $18／$23） | `2` |
| `max_ticket_cost_usd` | `board.py` | 一張票累計成本的上限，單位美金（`issues/152`）。**這個值是人挑的，沿用改制前的舊數字，沒有重新推導** | `30.0` |
| `queue_stall_seconds` | `push_driver.py` | 整條 queue 有 `ready-for-agent`（`Owner: push`）待派票且無在飛棒時，連續零進展超過幾秒後透過 `notify.sh` 主動告警（`issues/609`）；設 0 或負數停用 | `1800` |
| `queue_stall_cooldown_seconds` | `push_driver.py` | `push_driver` 全域 queue 停滯通知的冷卻秒數，避免連續洗版（`issues/609`） | `3600` |
| `touches_mode` | `push_driver.py`、`push_one.sh` | `Touches:` 重疊派工模式；合法值為 `"soft"`（優先錯開不重疊票，有空槽時每條重疊路徑在飛＋本輪已選合計最多 2 棒）或 `"strict"`（任一重疊即擋，最多 1 棒）；非法值退回預設。`After:` 與空 `Touches:` 在兩種模式皆維持硬擋 | `"soft"` |

欄位登記 `.protocol/docs/agents/protocol-config.fields.json` 是列表用的登記（鍵 → 類別 → 內建預設），**不是執行期來源**，工具不讀它。
類別：`repo`（repo 性質，寫進 `.protocol.json`）、`operational`（操作參數，可放 `.protocol.local.json`）、`retired`（已退場，附替代鍵）。
`install.sh` 首裝與升級時會印出「新版有、你還沒寫的欄位」與退場欄位警告，**不改你的任何檔案**；
它也會把 `.protocol.local.json` 加進消費端 `.gitignore`。
新增或退場一個鍵時，同步改這份登記（`tests/test_protocol_keys_are_documented.py` 的 `test_field_registry_*` 會擋缺漏）。

## 啟動前確認角色候選與權重

三組角色權重由 `protocol_config.resolve_role_policies()` 從同一份設定快照解析，三角色皆走權重制。缺省實作與 decider 均使用 Codex1/Claude1（可能用到 Claude）；review 缺省／空物件沿用實作；實作新舊鍵與 decider 的空物件 `{}` 均屬非法值，不能冒充缺省。已退場的 `decider_agents` 鍵不可留存，出現即拒絕裁決端派工。

`{"codex":0,"claude":0,"agy":8}` 保留三欄且只允許該角色自動選 AGY，AGY 不可用就等待。三欄全 0 是合法的「角色已停用自動派工」，將所需欄位改回正整數即可恢復。負數、浮點數、布林值、未知 agent、非物件與 null 均拒絕該角色；不會偷偷退回預設。review 沿用非法實作政策時也拒絕，獨立合法角色不受影響。整份 JSON 損壞或不可讀則所有角色政策拒絕派工；修好後下次解析自動恢復。其他一般設定維持既有相容讀法。

權重是相對分配，不是額度保留上限；啟動服務前應確認角色候選及來源。`agent_pick.py --json` 的 `policy` 欄包含角色、來源、原權重、正權重候選、錯誤或等待原因；選派前先排除 0，review 軟排除不會擴大候選池。implement 保留未知 quota 與 AGY 第三方池備援，review 不套用這兩項備援。

安裝／更新與 `--dry-run` 都只讀顯示這三組政策，不查 quota、不啟動模型或服務、不改既有設定。骨架刻意不填角色權重，保留上述缺省；缺省是資訊，請依額度用途決定是否明設。

以下完整範例適用於「實作只用 AGY、審核只用 Codex、裁決只用 AGY」的情境，不是通用最佳比例。每組保留三欄，0 不會成為備援：

```json
{
  "implement_agent_weights": {"codex": 0, "claude": 0, "agy": 8},
  "review_agent_weights": {"codex": 10, "claude": 0, "agy": 0},
  "decider_agent_weights": {"codex": 0, "claude": 0, "agy": 8}
}
```

舊鍵遷移前（只存在舊鍵時照舊運作，更新不代改）：

```json
{"push_agent_weights": {"codex": 2, "claude": 0, "agy": 8}}
```

遷移後，數值保持相同；備份原檔後把鍵名改為 implement：

```json
{"implement_agent_weights": {"codex": 2, "claude": 0, "agy": 8}}
```

新舊同值可並存，來源列出兩鍵；新舊異值會拒絕 implement 與沿用它的 review。修法是移除舊鍵或統一兩鍵；不要靠人工 `--agent` 繞過錯誤。上面的遷移後範例就是移除舊鍵的修法。

暫停三角色自動派工（合法等待，與非法設定拒派不同）：

```json
{
  "implement_agent_weights": {"codex": 0, "claude": 0, "agy": 0},
  "review_agent_weights": {"codex": 0, "claude": 0, "agy": 0},
  "decider_agent_weights": {"codex": 0, "claude": 0, "agy": 0}
}
```

恢復時把要使用的欄位改回正整數，例如三角色都只恢復 Codex：

```json
{
  "implement_agent_weights": {"codex": 1, "claude": 0, "agy": 0},
  "review_agent_weights": {"codex": 1, "claude": 0, "agy": 0},
  "decider_agent_weights": {"codex": 1, "claude": 0, "agy": 0}
}
```

票頭 `Agent:` 與 `DECIDER_LOOP_AGENT` 是池內固定偏好，0／移出池時等待。只有使用者當次手動 CLI `--agent` 可越過角色候選（含全 0），仍須通過配置、quota 與 pause 檢查；與票頭衝突仍需 `--override-agent`。人工例外只授權當階段，driver／chain 內部的 `--agent` 不取得此權限。每次啟動前重讀設定，下一次啟動生效；不追溯中止已啟動的棒，也不必重啟服務。

## 其他派工設定說明

`touches_mode` 同時控制 `push_driver.py` 的候選選擇與啟動器 `push_one.sh` 的首棒檢查：`soft` 模式放行第 2 棒重疊、第 3 棒起回傳 exit 6；`strict` 模式任一重疊即回傳 exit 6（明示 `--override-touches` 可覆寫）。看板的重疊提示也不代表 soft 模式下必定不能選派。

`domain_doc_note`、`max_concurrent`、`worktree_links`、`premerge_fast_checks`、`trunk_flake_rerun`、`push_pytest_addopts`、`claude_implement_model`、`claude_review_model`、`agy_implement_model`、`codex_implement_effort` 這十個鍵主要由 shell 端或 `protocol_config.py get` 讀取（其中 `max_concurrent` 亦由 Python 端 `board_model.py` 讀取），
讀法是 `protocol_config.py get <key> [<level>]`（值是按 `Level:` 分派的物件時，第二個參數選 Level）。`get` 介面只能用鍵名查詢，程式裡沒有透過 `configured()` 宣告預設值可以讓這個守衛拿來比對，
所以這十列刻意只檢查鍵名，不加 Python 預設值的標記。

**設了 `verify_prefilter_words` 的 repo，會失去 `pipeline_guard.sh` 的便宜前置過濾。**
那支 shell 不會去 parse JSON，因為那等於多一份解析器，而它存在的理由正是避免 spawn python。
代價是每個含管線的指令多花 ~28 ms，換來的是**不可能猜錯**。

**這兩個鍵是分開的；2026-08-19 之前只有前一個**（`issues/142`）。
當時 `pipeline_guard.py` 的判準是寫死的，所以設了 `verify_prefilter_words` 的 repo
**不但失去便宜的過濾，多跑的那一趟 python 還對它設的詞一律放行**：
`make verify-game | tail` 實測就被放行了。**想讓閘門認得自己的 verify 指令，要設 `exit_code_commands`。**

之所以把兩件事分開命名，是因為它們問的問題不同：前者問「這個字串值不值得 spawn python」（看有沒有出現），
後者問「這個指令的 exit code 是不是答案」（看**位置**）。如果合成一個鍵，
`protected_label` 那段講位置判斷的 docstring，讀起來就會像是涵蓋了它其實沒涵蓋的東西。

**清單是整份取代，不會合併。** 如果合併，就會安靜地留下一條在那個 repo 裡沒有意義的上游設定，
然後被當成「缺少的硬相依」回報出來。

## 範例：Godot 專案（poopgame）那 7 處的值

複製到 repo 根目錄，命名為 `.protocol.json`。**`protocol_features` / `product_features`
要換成那個 repo 自己 `.scratch/` 底下真的存在的目錄名**，下面這兩個只是佔位用的。

```json
{
  "protected_paths": ["saves", "data"],
  "protected_paths_reason": "這個指令會寫入 saves/data，已擋下（.protocol/tools/hooks/kill_guard.py）：{form}\n\nsaves 與 data 是這個 repo 的存檔，AGENTS.md 禁止在除錯、手動驗證、臨時腳本裡對它們做任何寫入或刪除。",
  "document_exemptions": [".scratch/", "docs/", "AGENTS.md"],
  "protocol_features": ["session-workflow"],
  "product_features": ["gameplay"],
  "verify_prefilter_words": [
    "verify", "verify-game", "godot4", "merge",
    "needs_reverify", "close_ticket", "push_one"
  ],
  "exit_code_commands": {
    "make": ["verify", "verify-game"],
    "git": ["merge"],
    "bare": ["godot4"],
    "scripts": ["needs_reverify.sh", "close_ticket.sh", "push_one.sh"]
  },
  "worktree_links": [
    {
      "path": ".venv",
      "consequence": "make verify 第一步就會死在 `.venv/bin/python: not found`"
    },
    {
      "path": ".godot",
      "consequence": "godot 會重建整個 import 快取，第一次跑要好幾分鐘"
    }
  ],
  "domain_doc_note": "decider 是工作流角色，不是領域角色。要動遊戲設計或數值時才讀 AGENTS.md。"
}
```

## 不在這裡的那一格：`make verify`

`verify_lock.sh` 的用法是 `verify_lock.sh <command> [args...]`，包的是任意指令；
`rg "make verify" tools/` 找到的每一處都是註解或印給人看的訊息，**沒有一處是程式會走到的路徑**。
所以這不是耦合，而是約定**消費者要提供一個叫 `verify` 的 make 目標**。這是名字上的約定，
不是設定值。設定檔不處理它，協定也不該「知道」verify 在做什麼。

## 加一個鍵之前

**先問：這是不是只是「那個 repo 的名字不一樣」？** 是的話，它就屬於這裡。
如果不是，而是那個 repo 需要**不同的行為**，它就不屬於這裡。
因為能改變行為的設定檔，會讓兩邊的工具在同一份原始碼下做出不同的事，
而這正是這張票要消滅的問題，只是換個地方存在而已。

## 本機操作參數覆寫

`.protocol.json` 進 Git，保存 repo 性質；`.protocol.local.json` 不進 Git，只保存本機操作參數。消費者請自行把 `.protocol.local.json` 加進 `.gitignore`。

本機檔固定讀主樹（所有 worktree 共用），與 `.protocol.json` 按頂層鍵淺層合併，本機值整個取代同名物件，不做深層合併。沒有 `.protocol.json` 時也能覆寫預設值。本機檔不存在時靜默；非法 JSON 或頂層不是 object 時，與 `.protocol.json` 壞檔同樣處理。非白名單鍵會忽略，並在每個行程最多警告一次，不影響合法設定。

白名單：`implement_agent_weights`、`review_agent_weights`、`decider_agent_weights`、`claude_implement_model`、`claude_review_model`、`claude_effort`、`codex_implement_effort`、`agent_wall_clock_seconds`、`agent_stall_seconds`、`max_concurrent`、`max_landed_legs`、`max_leg_hits`、`max_ticket_cost_usd`、`host_health_guard_enabled`、`host_load_pause_ratio`、`host_load_resume_ratio`、`host_load_alert_seconds`、`queue_stall_seconds`、`queue_stall_cooldown_seconds`、`audit_interval_days`、`decider_max_turns_per_hour`。

測試可用環境變數 `PROTOCOL_LOCAL_CONFIG_PATH` 注入本機檔路徑。

調整權重前先移除或統一 `.protocol.json` 的舊鍵 `push_agent_weights`：若它與本機 `implement_agent_weights` 不同值，仍會依別名衝突規則拒絕派工。查看有效值可用 `./.protocol/tools/lib/protocol_config.py get <key>`；修正設定時須同時檢查兩檔。
