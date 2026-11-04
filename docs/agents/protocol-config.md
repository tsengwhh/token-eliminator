# `.protocol.json`：消費者唯一要編輯的檔案

`session-workflow/issues/94`。把這套協定裝進第二個 repo（一個 Godot 專案）時，
**改了 7 支工具的原始碼**，而那 7 處沒有一處是「那個 repo 需要不同的行為」，
全部是「那個 repo 的名字不一樣」。那份拷貝因此 diff 不回上游。

現在那 7 處都讀 `tools/protocol_config.py`，而它讀 repo 根目錄的 `.protocol.json`。
**`tools/` 因此可以整個覆蓋**——同步從「比對改過哪幾行」變成「蓋過去」。

**本 repo 沒有這個檔案，而那是刻意的**：它走預設值，所以預設值每天都在被執行。
一份沒有人跑的預設值，是一份沒有人會發現它壞掉的預設值。

## 為什麼是 JSON，為什麼在根目錄

- **JSON 不是 TOML**：這些工具跑在裸的 `python3` 底下（hook 刻意不用 `.venv`，
  理由見 `pipeline_guard.sh`），所以直譯器版本是機器上有什麼算什麼。`tomllib` 要 3.11+，
  `json` 一直都在。TOML 買到的是註解，而一個消費者編輯七個值不需要註解到
  值得冒「守衛安靜地沒載入」的風險——**這份文件就是那些註解**。
- **根目錄、點開頭**：它是協定讀的基礎設施，不是每天有人編輯的文件，
  所以放在 `.worktreeinclude` 旁邊而不是 `docs/` 裡。
- **找不到不是錯誤，也不印警告**：本 repo 每一次執行都會走那條路徑，
  而一個每次都印的警告等於沒有警告。

## 鍵用協定的詞，不用領域的詞

讀到的應該是「這個協定需要知道什麼」，不是「上游那個 repo 長什麼樣」——
所以是 `protected_paths` 不是 `database`，是 `document_exemptions` 不是 `coach_files`。

| 鍵 | 誰讀它 | 意思 | 本 repo 的預設 |
|---|---|---|---|
| `decider_agents` | `decider_select.py` | 裁決端候選順序（僅支援 codex、claude）；未知額度會排除，首個通過即停止查詢 | `["codex", "claude"]` |
| `decider_min_quota_percent` | `decider_select.py` | 裁決端 5h 與週額度剩餘百分比的最低值 | `15` |
| `protected_paths` | `kill_guard.py` | Bash 層絕不可被寫入／移除的檔名（**比對 basename，不是路徑**——`["saves"]` 擋得住 `rm -rf saves`，**擋不住 `rm -f saves/world.dat`**，要保護目錄底下的個別檔案這個鍵做不到） | `["app.db"]` |
| `protected_paths_reason` | `kill_guard.py` | 擋下寫入時印給人看的整段訊息，含 `{form}` 佔位符（會被填入命中的那個寫入形式）。**整段換，不是填名字**——只把名字模板化會產出「saves 是正式開發資料庫」這種半領域的句子 | 本 repo 現在印的那一整段中文（`CLAUDE.md` 的 Production DB Hard Guard 那句） <!-- default: "這個指令會寫入 app.db，已擋下（tools/kill_guard.py）：{form}\n\napp.db 是正式開發資料庫，CLAUDE.md 的 Production DB Hard Guard 禁止在除錯、手動驗證、臨時腳本裡對它做任何寫入或 schema 操作。\n要動資料就複製一份：`cp app.db /tmp/app_debug_copy.db`（這個方向沒有被擋），或用 pytest 的資料庫。唯讀查詢用 `sqlite3.connect(\"file:<絕對路徑>?mode=ro\", uri=True)`。\n這裡沒有 override 旗標，這是刻意的——真的需要就請使用者在自己的終端機做。" --> |
| `document_exemptions` | `needs_reverify.sh`、`unmerged_work.py` | 改動它們**不會**改變 `make verify` 的結論，因此不必重跑、也不算未合併的工作。**結尾有 `/` 表示前綴，沒有表示整個路徑** | `.scratch/`、`docs/`、`CLAUDE.md`、`COACH.md`、`CONTEXT.md`、`FITTER.md`、`TRAINING_STATE.md` <!-- default: [".scratch/","docs/","CLAUDE.md","COACH.md","CONTEXT.md","FITTER.md","TRAINING_STATE.md"] --> |
| `protocol_features` | `board.py` | `.scratch/` 底下哪些 feature 目錄算「維護協定本身」 | `session-workflow`、`push-lifecycle`、`two-clients` <!-- default: ["session-workflow","push-lifecycle","two-clients"] --> |
| `product_features` | `board.py` | 另一半。**兩份清單都沒列到的目錄會被印出來**，因為一個沒被算進去的目錄會安靜地把比例往下拉 | 十個產品 feature <!-- default: ["architecture","frontend-ui","p2-model-retirement","plan-calendar-ui","plan-detail-honesty","planner-serves-prescription","planner-two-modules","readiness-signals","training-system","weekly-report-readonly"] --> |
| `verify_prefilter_words` | `pipeline_guard.sh` | **只影響廉價前置過濾**：出現這些字才值得 spawn python。**不影響閘門認得哪些指令**——那是下一列（`issues/142`） | `verify`、`test-backend`、`merge`、`pytest`、`npm`、三支工具名 <!-- default: ["verify","test-backend","merge","pytest","npm","needs_reverify","close_ticket","push_one"] --> |
| `exit_code_commands` | `pipeline_guard.py` | **exit code 就是答案的指令**，判的是位置不是出現：`rg pytest tools/ \| head` 會放行。兩個保留鍵 `bare`（指令本身，如 `pytest`）與 `scripts`（腳本名），**其餘每個鍵是指令名、值是它的子指令**（`make` → `verify`） | `make: verify/test-backend`、`git: merge`、`npm: test`、`bare: pytest`、`scripts:` 三支工具名 <!-- default: {"make":["verify","test-backend"],"git":["merge"],"npm":["test"],"bare":["pytest"],"scripts":["needs_reverify.sh","close_ticket.sh","push_one.sh"]} --> |
| `worktree_links` | `new_worktree.sh` | 新 worktree 要從主樹借哪些被 gitignore 的路徑，以及**借不到的後果**（那句話會印給人看） | `.venv`、`frontend/node_modules` |
| `domain_doc_note` | `session_start_brief.sh` | 開場對 decider 說的那一句：領域規則書在哪、什麼時候才要讀 | 指向 `COACH.md` 的那一句 |
| `premerge_fast_checks` | `integrate.sh --post-merge` | 字串清單，每一條是一行 shell 指令，在 worktree 裡 merge master 之後、`--ff-only` 之前跑（輸掉 race 重試時照樣再跑）。**任一條失敗 → exit 12、master 不動、印出是哪一條。** 放**秒級**的靜態檢查（lint、typecheck），不要放全套（`issues/237`）；全套仍由合併後的驗證者跑 | 無（空清單，行為不變） |
| `premerge_related_tests` | `integrate.sh --post-merge` | 布林值。`true` 時在 `--ff-only` 之前，用 `related_tests.py` 找出「提到被改模組的測試」與新增檔案的盤點型測試，扣掉呼叫端指令已含的檔案後在 worktree 跑；紅 → exit 12、master 不動。worktree 沒有 `tests/` 或 `.venv/bin/python` 時略過。設 `false` 整段略過（`issues/278`） | `true` <!-- default: true --> |
| `max_concurrent` | `push_one.sh` | PUSH 一次可以有多少棒在飛（`issues/91`）。**這個數字不是從任何消費者的 `make verify` 秒數推出來的**（`issues/149`：舊的推導用錯的秒數，換掉後發現這個現象本身量不到），它保護的是這台機器的負載與同時跑 N 棒的 API 成本。`CLAUDE_PUSH_MAX_CONCURRENT` 永遠優先於它 | `3` |
| `max_landed_legs` | `board.py` | 一張票允許併回的最大棒數（`issues/152`）。**值是手挑的，沿用改制前的舊數字，不是重新推導出來的** | `6` |
| `max_leg_hits` | `board.py`、`push_one.sh`（手動派工同一個判準，`exit 4`） | 一張票允許撞牆（未併回）的最大棒數（`issues/152`，門檻改自 `issues/176` 的回測）。**值是手挑的**：單次撞牆的四張票平均 $11.7，全部在界限內結案；連續兩次才是訊號（`170` 撞五次、`166` 撞三次，門檻 2 分別攔在第 3 棒，省下約 $18／$23） | `2` |
| `max_ticket_cost_usd` | `board.py` | 一張票允許累計的美金成本上限（`issues/152`）。**值是手挑的，沿用改制前的舊數字，不是重新推導出來的** | `30.0` |

`domain_doc_note`、`max_concurrent`、`worktree_links`、`premerge_fast_checks` 只由 shell 端以
`protocol_config.py get <key>` 讀取；shell 介面只提供鍵名查詢，沒有程式內的
預設值可供這個守衛比對。因此這四列刻意只檢查鍵名，不加 Python 預設值標記。

**設了 `verify_prefilter_words` 的 repo 會失去 `pipeline_guard.sh` 的廉價前置過濾**
（那支 shell 不會去 parse JSON——那就是第二份解析器，而它存在的理由正是避免 spawn python）。
代價是每個含管線的指令多 ~28 ms，換到的是**沒有猜錯的可能**。

**這兩個鍵是分開的，而 2026-08-19 之前只有前一個存在**（`issues/142`）：
那時 `pipeline_guard.py` 的判準是寫死的，所以設了 `verify_prefilter_words` 的 repo
**失去廉價過濾、而多付的那一趟 python 對它設的詞一律回答放行**——
`make verify-game | tail` 實測放行。**要讓閘門認得自己的 verify 指令，設 `exit_code_commands`。**

兩件事分開具名的理由：前者問「這個字串值不值得 spawn python」（出現），
後者問「這個指令的 exit code 是不是答案」（**位置**）。合成一個鍵會讓
`protected_label` 那段講位置判斷的 docstring 讀起來涵蓋它其實沒涵蓋的東西。

**清單是整份取代，不是合併。** 合併會安靜地留下一條在那邊沒有意義的上游設定，
然後把它當成「缺少的硬相依」報出來。

## 範例：Godot 專案（poopgame）那 7 處的值

抄到 repo 根目錄叫 `.protocol.json`。**`protocol_features` / `product_features`
要換成那個 repo 自己 `.scratch/` 底下真的存在的目錄名**——下面兩個是佔位用的。

```json
{
  "protected_paths": ["saves", "data"],
  "protected_paths_reason": "這個指令會寫入 saves/data，已擋下（tools/kill_guard.py）：{form}\n\nsaves 與 data 是這個 repo 的存檔，AGENTS.md 禁止在除錯、手動驗證、臨時腳本裡對它們做任何寫入或刪除。",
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

`verify_lock.sh` 的簽名是 `verify_lock.sh <command> [args...]`，它包的是任意指令；
`rg "make verify" tools/` 的每一個命中都是註解或印給人看的訊息，**沒有一條是程式路徑**。
所以那不是耦合，是**消費者要提供一個叫 `verify` 的 make 目標**——一個名字的約定，
不是一個設定值。設定檔不處理它，協定也不應該「知道」verify 是什麼。

## 加一個鍵之前

**先問它是不是「那個 repo 的名字不一樣」。** 是 → 它屬於這裡。
不是（那個 repo 需要**不同的行為**）→ 它不屬於這裡，
因為一個能改變行為的設定檔，會讓兩邊的工具在同一份原始碼下做不同的事，
而那正是這張票要消滅的東西，只是換了個地方住。
