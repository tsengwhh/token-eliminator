# 打包這套多 session 工作流到別的 Claude 環境

**這份文件回答「要包哪些檔案、放在哪一層、以及裝進一個已經有自己 `CLAUDE.md` 的專案時怎麼不汙染它」。**
所有清單都是 2026-08-11 在本 repo 逐項數過的，每一節都附重數的指令——**不要相信清單，要相信指令。**

**它不重複 `README.md` 的「移植到別的 repo 要帶什麼」那一節**（那一節講的是散文與領域的邊界），
**也不重複 `ARCHITECTURE.md`**（那一份回答「這套跟一般的平行 multi-agent 差在哪」，是給外人看的）。
**這一份講的是檔案、路徑與裝配。** 三份一起讀。

> ## ⚠ 本文大部分描述的是 P4 之前的 PULL 形狀（2026-08-15 起）
>
> `push-lifecycle/issues/07`（P4）刪掉了「等工作的那一半」：`tools/inbox_watch.sh`、
> 三個 implementer 槽、槽位認領與 `roster.py` 的槽位那一半。**本文的清單、行數與
> 「缺一個就有機制不成立」那張表都是在那之前數的，第一行數的就是已經不存在的
> `inbox_watch.sh`。**
>
> **要移植的話，先讀 `docs/plans/2026-08-12-push-lifecycle-migration.md` 與
> `.scratch/push-lifecycle/issues/07`**，它們說明現在的形狀：票在 git 裡、
> 唯一的位址是 `decider`、回合結束時 `stop_gate.sh` 自己讀 `inbox_scan`，
> **沒有任何行程需要活著**。
>
> **這一段是刻意用警告而不是改寫**：本文的價值在於它是逐項數過的紀錄，
> 而把數字改成今天的會讓那份稽核軌跡消失；**一份被悄悄更新的清單讀起來跟一份新數過的一樣。**
> 真的要一份 P4 之後的移植文件時，那是一次新的清點，不是這一份的編輯。

---

## 0. 一句話的架構：四層，而只有第一層是 harness 的

```
① harness 接線      .claude/settings.json 的三個 hook          ← 沒有它，其餘三層一行都不會被執行
② 可執行檔          tools/ 的 13 個核心腳本                     ← 協定的機制
③ 執行期狀態        $XDG_RUNTIME_DIR/claude-inbox-watch/        ← 不打包，跑起來才產生
④ 散文與票          docs/agents/ + .scratch/ + CLAUDE.md 的一小塊
```

**承重的順序是 ①②④③**：hook 不接上，`roster.py` 再完整也沒有人會去跑它。
**而多數移植失敗會發生在 ①**，因為它是唯一一個「目標專案可能已經有自己的東西」的地方。

---

## 1. 第 ① 層：`.claude/settings.json` —— **這是合併，不是複製**

本 repo 目前的接線（重數：`python3 -c "import json;print(json.load(open('.claude/settings.json'))['hooks'].keys())"`）：

| hook | matcher | 指令 | 沒有它會怎樣 |
|---|---|---|---|
| `PreToolUse` | `Bash` | `bash tools/kill_guard.sh` | **領域專屬**（見 §6），純協定用不到 |
| `SessionStart` | `startup\|resume\|clear\|compact\|fork` | `bash tools/session_start_brief.sh` | **開場不會印角色／槽位／有沒有票**——新 session 完全不知道自己在協定裡 |
| `Stop` | （無）| `bash tools/stop_gate.sh` | **票會被漏掉而沒有任何訊號**。這是整套的送達通道 |

**非 hook 的鍵**：`worktree`（`baseRef: "head"`）、`statusLine`。

**合併規則，逐鍵**：

```
hooks.SessionStart / hooks.Stop / hooks.PreToolUse   陣列 → append 一筆，不要覆蓋既有的
worktree.baseRef                                    只有目標專案沒有 origin 時才需要設 "head"（見下）
statusLine                                          不要動 —— 那是使用者的個人偏好
```

- **`worktree.baseRef: "head"` 不是通用建議。** 本 repo 需要它是因為**沒有 `origin`**，
  而預設的 `"fresh"` 會從 `origin/<default>` 開分支。**目標專案有正常的 `origin` 就不要設它。**
- **`Stop` hook 沒有 matcher 是刻意的**：它要對每一次回合結束都跑。
- **hook 的順序有意義**：`PreToolUse` 是同步阻擋，多個 hook 會依序跑，
  所以塞在既有 hook 前後會改變別人的行為。**append 到最後最安全。**

---

## 2. 第 ② 層：`tools/` —— 13 個核心 + 選配，以及**不要帶的**

### 2.1 核心（缺一個就有機制不成立）

| 檔案 | 行數 | 它是什麼 |
|---|---|---|
| `inbox_watch.sh` | 721 | 阻塞式收件匣。**同時做兩件事**：用 `flock` 原子認領槽位、`inotifywait` 等票 |
| `roster.py` | 920 | 唯一的「誰在崗」入口。歸屬看 `.claimed`，在不在聽看 `flock` |
| `stop_gate.sh` | 371 | 回合結束的閘門。**這是送達通道本身** |
| `stop_gate_turn.py` | 77 | 記「這一輪擋過哪些票」（擋的粒度是票不是輪） |
| `session_start_brief.sh` | 177 | 開場印出當下算出來的角色／槽位／待辦 |
| `session_role.py` | 161 | 角色解析：`SESSION_ROLE` → `CLAUDE_SESSION_ROLE` → 面板名字 → 預設 |
| `list_claude_sessions.py` | 181 | 從行程祖先鏈回答「我是哪一個 session」`--me` |
| `inbox_scan.py` | 92 | 掃 `.scratch/` 找指名給某個位址的票 |
| `protocol_ref.py` | 145 | **票住在 git 的哪一條 ref**（推導，不寫死 `master`）|
| `rule_hit.py` | 112 | 守衛命中時記一行到 `rule-hits.log`（稽核軌跡）|
| `watcher_standdown.py` | 155 | 「刻意不掛」的宣告，讓閘門不要重複唸 |
| `new_issue.sh` | 186 | 原子配票號（`flock`：掃描與建檔是同一個臨界區）|
| `check_queue.py` | 447 | 比對 `QUEUE.md` 與各票 header，不一致就 `exit 1` |

**重數依賴關係**：

```bash
for f in inbox_watch.sh stop_gate.sh session_start_brief.sh roster.py; do
  printf "%-26s -> " "$f"
  grep -ohE "tools/[a-z_]+\.(sh|py)" tools/$f | sort -u | sed 's|tools/||' | tr '\n' ' '; echo
done
```

### 2.2 選配（各自獨立，可以只帶其中幾個）

| 檔案 | 買到什麼 | 不帶的後果 |
|---|---|---|
| `needs_reverify.sh` (273) | 輸掉 master race 時免重跑 `make verify`，`--integrate` 一次做完 | 每次輸都重跑全套（本 repo 實測一次 4 分 09 秒，連輸七次）|
| `telegram_watch.sh` (233) + `telegram_parse.py` (71) + `notify.sh` (49) | 從手機問問題／收通知 | 只剩終端一個通道 |
| `kill_guard.sh` (49) + `kill_guard.py` (1117) | **領域專屬的 DB 守衛**，見 §6 | 目標專案若沒有要保護的檔案，本來就不需要 |
| `verify_head_guard.sh` (48) | 驗證期間 HEAD 動了就大聲失敗 | 一段驗證可能跨越別人的 merge 而無人知曉 |
| `statusline.py` (167) | 狀態列顯示 | 純顯示 |

### 2.3 **不要帶**（本 repo 的領域工具或一次性探針）

```
usb_*.sh (4 個)                  這台機器的 USB 同步
decoupling_calibration_probe.py  一次性量測，且寫死 app.db 的絕對路徑
mmp_sustained_probe.py           同上
usage_report.py                  本 repo 的用量報表
```

---

## 3. 第 ③ 層：執行期狀態 —— **不打包，但要知道它在哪**

```
$XDG_RUNTIME_DIR/claude-inbox-watch/          （沒有 XDG_RUNTIME_DIR 就落回 /tmp）
  <slug>-<hash>.lock       flock 的目標：誰在聽
  <slug>-<hash>.claimed    {"address","session_pid","proc_start"} ← 槽位歸屬
  <slug>-<hash>.seen       已送出過的票，避免重複通知
```

- **歸屬與在不在聽是兩個問題**，所以是兩個檔案。合併它們是本 repo 踩過的坑。
- **這個目錄絕不可以在任何測試會 `git add -A` 的樹裡面**——
  一個還在跑的 watcher 寫暫存檔再 rename，而 `git add -A` 會掃到它。
  本 repo 有 16 個出口，全部修過（見 `session-workflow/issues/66`）。
  **移植時如果你抄了測試，這條不變式要一起抄。**

---

## 4. 第 ④ 層：散文與票

### 4.1 `docs/agents/` —— 整份帶走（6 個檔案，1560 行）

```
README.md                    301   可移植的邊界、帳單
cross-session-decisions.md   897   協定本體：路由、只列不裁、突變紀律、拉不是推
decider-role.md              165   裁決端這個角色怎麼運作
issue-tracker.md             115   票檔格式
triage-labels.md              38   五個 Status 值
domain.md                     44   領域詞彙表的維護方式（結構可帶，內容要換）
```

### 4.2 `.scratch/` —— **帶結構，不帶內容**

```
.scratch/
  QUEUE.md                 ← 帶「冷啟動接手」那一段（結構照抄），待辦表清空
  QUEUE-archive.md         ← 空檔
  WATCHER-STANDDOWN.md     ← 空檔（`watcher_standdown.py` 讀它）
  rule-hits.log            ← 空檔（append-only，各 session 附加）
  <feature>/issues/NN-<slug>.md
```

**票檔的前兩行是唯一的位址**，機制只讀那兩行：

```
Status: needs-triage | needs-info | ready-for-agent | ready-for-human | needs-review | needs-close | resolved | wontfix | draft
Owner:  decider | implementer-1 | implementer-2 | implementer-3
```

### 4.3 `tests/` —— 40 個檔案，帶走，但要知道代價

```bash
# 重數
for t in tests/test_*.py; do grep -qE "(inbox_watch|stop_gate|roster|new_issue|check_queue|session_role|session_start|list_claude_sessions|rule_hit|inbox_scan|watcher_standdown|protocol_ref|needs_reverify)" $t && echo $t; done | wc -l
```

**本 repo 量到的代價（2026-08-10）**：協定測試是 **11% 的測試數，71% 的 `make verify` 牆鐘時間**
（281 條／177.57s，其餘 2262 條／71.4s，每條貴 20 倍）。
**原因是每一條都 spawn 子行程並等一個寫死的超時**，不是條數多。

**它們仍然要帶**，因為那 40 個檔案就是所有裁決的證人——**沒有它們，這套協定只是散文。**
但要有心理準備：目標專案的 `make verify` 會變慢，而**慢的是這一部分**。

**而最重要的一件事已經量過了：這些測試不需要 `tests/conftest.py`。**
本 repo 的 `conftest.py` 是完全領域耦合的（`import app.db`、`from app import models`、
設 `DATABASE_URL`、autouse 的 schema 與 `reset_db`），**如果協定測試依賴它，種子就得連著整個 `app/`。**

實測（2026-08-11，`/tmp` 的丟棄式 repo，**沒有任何 conftest**）：

```
13 個核心 tools + 3 個 helper（armed_watcher / scratch_tree / fake_client）
+ 2 個協定測試檔 + git init
→ 5 passed in 0.13s
```

**它們用的 fixture 全部定義在測試檔自己或 `armed_watcher.py` 裡**
（`state`／`tool_copy` 在 `test_unreadable_is_not_unowned.py`、`poller` 在
`test_telegram_watch_lock.py`、`log` 在 `test_rule_hit.py`、`tree` 在 `armed_watcher.py`、
`slots_clean` 在 `test_session_slots.py`），**其餘只有 pytest 內建的 `tmp_path` 與 `monkeypatch`。**

**所以種子是可自足的，而這一格是「能不能打包」的關鍵。**

---

## 5. **`CLAUDE.md` 的汙染問題** —— 這是整份文件最重要的一節

目標專案幾乎一定已經有自己的 `CLAUDE.md`。而問題的形狀是：
**`CLAUDE.md` 是唯一會被自動載入的散文，其他檔案都要「有人去讀」。**
所以誘惑是把協定全部塞進去，而那正是汙染。

### 5.1 先講一個反直覺的事實：**大部分根本不需要進 `CLAUDE.md`**

本 repo 的 `CLAUDE.md` 開頭逐字寫著：

> **開場步驟不寫在這裡。** `tools/session_start_brief.sh` 掛在 `SessionStart` hook 上，
> 每次啟動與壓縮之後都會印出**當下算出來的**角色、槽位、有沒有票在等你、以及要跑的指令。

**兩份都在講同一件事時，留下會自己更新的那一份。** hook 是算出來的，散文會過期，
**而過期的散文讀起來跟正確的一樣。**

**所以「這個 session 現在該做什麼」全部由 hook 講，不進 `CLAUDE.md`。**

### 5.2 那還剩什麼非進去不可

只剩**跨回合、在 hook 沒有機會說話的時候仍然必須成立**的規則。本 repo 的經驗是四條：

1. **收尾路由**（做完寫 `needs-review` 給下一棒，不自己關票；Resolution 有「只列不裁」時改 `needs-triage` / `decider`）
2. **不一致要說出來，不要安靜地調整**（把落差顯示出來等人決定，不要把數字改到看起來對）
3. **多 session 一律 worktree，整合順序是先併入→再驗證→最後 `--ff-only`**
4. **`Owner:` 只寫槽位**，不寫面板名字

**其餘全部指過去。**

### 5.3 建議做法：**標記塊 + 指路**，而標記是為了讓下一次更新是機械的

在目標專案的 `CLAUDE.md` 裡加一塊，**用註解標記把它圍起來**：

```markdown
<!-- multi-session-protocol:begin v1 -->
## 多 session 工作流（協定）

**開場照 `SessionStart` hook 印的做**——它印的是當下算出來的角色、槽位與待辦，
這裡不重複（會過期的那一份不留）。

**收尾**：做完最後一筆改動 → `Status: needs-review` / `Owner:` 下一個實作端槽（1→2→3→1）。
**不自己關票。** Resolution 裡有「只列不裁」那一節 → `needs-triage` / `Owner: decider`。

**落差只列不裁**：跟規格不一致時可以不服從，**但不可以安靜地自行調整**。
把落差寫成問題 append 在票底、改那兩行 header、commit，然後繼續做不受影響的部分。

**多 session 一律用 worktree**，整合順序：`git -C <wt> merge master` → `make verify` →
`git -C <repo> merge --ff-only <branch>`。**`--ff-only` 不可以接 pipeline**（exit code 會變成 filter 的）。

**`Owner:` 只寫槽位**（`decider`／`implementer-1..3`），面板名字不是位址。

完整協定：`docs/agents/cross-session-decisions.md`。裁決端：`docs/agents/decider-role.md`。
<!-- multi-session-protocol:end -->
```

**標記塊買到三件事**：

| | |
|---|---|
| **更新是替換，不是手工 merge** | 下一版的包用 `begin/end` 之間整段換掉，不碰目標專案自己寫的任何一行 |
| **移除是乾淨的** | 不想要了就刪這一塊 |
| **可以有守衛** | 一條測試斷言標記存在、且塊內容與包裡的版本相同——**不同就大聲失敗，讓人刻意決定**，而不是安靜漂移 |

**`v1` 那個版本號是刻意的**：沒有它，你分不出「使用者改過這一塊」與「這一塊是舊版」。

### 5.4 三個方案的比較，以及為什麼不選另外兩個

| 方案 | 代價 |
|---|---|
| **A. 標記塊 + 指路**（建議）| 約 15 行的足跡；**指過去的部分依賴模型真的去讀** |
| B. 全文塞進 `CLAUDE.md` | 本 repo 的 `CLAUDE.md` 是 55 KB，而**協定只佔其中一部分**。塞進別人的檔案 = 每次更新都是手工 merge，且擠掉他們自己的規則 |
| C. 完全不改 `CLAUDE.md`，只靠 hook | **hook 只在開場與回合結束說話**。「只列不裁」要在**做到一半發現落差時**成立，而那時沒有 hook 在跑 |

**C 的失敗形狀本 repo 實際發生過**：一條只存在於對話裡的約定（回應語言用繁中），
**接手的 session 一路用英文回應**，因為 `CLAUDE.md`／`settings.json`／`docs/` 全都沒有寫。
**只存在於對話裡的約定，下一個 session 不會知道。**

### 5.5 `AGENTS.md`：**如果目標環境有第二個 client，不要用 symlink**

本 repo 量到的：Codex 自動載入的是 `AGENTS.md`，而它的 `project_doc_max_bytes` 預設 **32768**。
`CLAUDE.md` 是 55014 bytes → **symlink 會靜默截斷，而被切掉的是尾巴那幾節。**
**一份被截斷的規則書讀起來跟完整的一樣。**
做法是手寫一份摘要 + 指路，並用一條測試釘住大小上限（保留一點餘裕，本 repo 當時用 4096 bytes）。

**而本 repo 的那一份 2026-08-13 由使用者刪掉了，理由要跟著這一節走**：
Codex 合作結束之後它**沒有讀者、只有編輯者**，實作端在做別的票時順手往裡面補規則，
於是它成為一個只會累積錯誤的地方。使用者的原話是
「又有人誤觸，把他砍掉，不然一直寫錯東西進來」。

> **所以「手寫一份摘要」有一個沒有寫出來的前置：那個 client 要真的還在讀它。**
> **一份沒有讀者的摘要不是文件，是一個等著分岔的副本。**

**移植時的判準因此是兩步**：目標環境**現在**有第二個 client 在讀那個檔名嗎？
有 → 手寫摘要 + 大小測試（不要 symlink，理由如上）。
沒有 → **不要建立它**，把規則留在單一那一份裡。

---

## 6. 移植時**必須換掉**的具名項（量到的五處）

```bash
# 重數
for f in tools/*.sh tools/*.py; do
  hit=$(grep -ohE "COACH\.md|FITTER\.md|TRAINING_STATE\.md|app\.db|planner" "$f" | sort -u | tr '\n' ' ')
  [ -n "$hit" ] && printf "%-34s %s\n" "${f#tools/}" "$hit"
done
```

| 檔案 | 寫著什麼 | 怎麼處理 |
|---|---|---|
| `tools/session_start_brief.sh` | `COACH.md` | 換成目標專案的領域規則書，或整句刪掉 |
| `tools/statusline.py` | `COACH.md`、`app.db` | 純顯示，最省的做法是不要帶 |
| `tools/needs_reverify.sh:48` | 豁免清單具名 `COACH.md`／`FITTER.md`／`TRAINING_STATE.md` | **換成目標專案的根目錄 `.md`**。**注意 `README.md` 刻意不在清單裡**，因為本 repo 有三個測試讀它的內容——目標專案要自己重做這個判斷 |
| `tools/kill_guard.py` | `app.db`（1117 行整個是這件事）| **領域專屬**。目標專案沒有要保護的檔案就不要帶；有的話換檔名，並保留它 docstring 裡「蓋不到什麼」那一節的形式 |
| `tools/inbox_watch.sh` | `planner`（註解裡的例子）| 無害，改字即可 |

**好消息：協定腳本裡沒有寫死的絕對路徑。** repo 根目錄是 `Path(__file__).resolve().parent.parent` 推導的。
（`decoupling_calibration_probe.py` 與 `mmp_sustained_probe.py` 有寫死，但那兩個在「不要帶」清單裡。）

---

## 7. 外部依賴

```bash
# 重數
for c in inotifywait flock curl python3 git; do printf "%-12s " $c; command -v $c || echo "缺"; done
```

| 依賴 | 誰要用 | 缺了會怎樣 |
|---|---|---|
| `inotifywait`（inotify-tools）| `inbox_watch.sh`、`new_issue.sh` | **阻塞式等票不成立**，只能退回輪詢 |
| `flock`（util-linux）| `inbox_watch.sh`、`new_issue.sh`、`telegram_watch.sh`、`session_start_brief.sh` | **槽位認領與票號配發失去原子性**——本 repo 實測四個 session 併行時撞號五次 |
| `python3` | 大部分 | —— |
| `git` | 幾乎全部 | 票的傳輸就是 git |
| `curl` | `notify.sh`、`telegram_watch.sh` | 只影響 Telegram 通道 |

**環境變數**：`TELEGRAM_BOT_TOKEN`、`TELEGRAM_CHAT_ID`（放 `.env`，不進 git）；
`SESSION_ROLE`（新）或 `CLAUDE_SESSION_ROLE`（舊）；`XDG_RUNTIME_DIR`（見下）。

### 7.1 `$XDG_RUNTIME_DIR` 必須真的存在，而「沒設就落回 `/tmp`」不涵蓋「設了但不能用」

**2026-08-12 在 WSL2 上實際發生，而它讓協定的一半停擺**：一次意外關機之後
`/run/user/1000` 不存在（tmpfs，跟著重開機消失），而 systemd-logind **沒有重建它**
——`loginctl show-user 1000` → `User ID 1000 is not logged in or lingering`。
**WSL2 這次起來沒有登入 session。**

**環境變數還在**（`XDG_RUNTIME_DIR=/run/user/1000/`，繼承下來的），而 `/run/user` 是
`root:root 755`，所以那個目錄**建不進去**。後果：

```
inbox_watch.sh   mkdir 失敗 → flock: 9: Bad file descriptor
                 → 誤報「這個槽已經有人在崗」（持有者空白）   ← 假話
roster.py        報「無主 · 從未掛上」                        ← 也是假話，真相是「問不出來」
new_issue.sh     開不了票（它用 flock 配票號）
還能用           check_queue.py · board.py · close_ticket.py（純檔案操作）
```

**修法（換到別的機器遇到就照這個做）**：

```bash
# ① 先確認是不是這一格
ls -ld "$XDG_RUNTIME_DIR"            # 不存在 → 就是這一格
loginctl show-user "$(id -u)"        # 「not logged in or lingering」→ 確認

# ② 永久修（建議，2026-08-12 使用者選了這個）
sudo loginctl enable-linger "$(whoami)"     # 之後開機就會有 /run/user/<uid>
ls /var/lib/systemd/linger/                  # 應該看到你的帳號名

# ③ 臨時修：開一個正常的登入 session（例如 ssh localhost）
```

**不要為了繞過它去強制走 `/tmp`。** 這一格是裁決而不是實作判斷：
**目錄回來之後會有兩個命名空間**——某些 session 用 `/tmp`、某些用 `/run/user/<uid>`，
**兩邊都會認為自己擁有同一槽**。**那比沒有 watcher 更糟**
（沒有 watcher 只是訊息不到；分裂是兩個人同時做同一張票）。

**掛不上而原因在人那一層的時候，用 `.scratch/WATCHER-STANDDOWN.md` 宣告**
（`watcher_standdown.py`：要有到期時刻與理由，失敗方向是「擋」）。
2026-08-12 實際用過兩筆，而它讓 `stop_gate.sh` 安靜而 `roster.py` 照樣報異常
——**那個分工正是它的設計**。

**誤診本身另有一張票**：`session-workflow/issues/75`。

---

## 8. 兩個已知的移植風險（本 repo 量過，但只在這個環境驗過）

### 8.1 **`roster.py` 的孤兒判定寫著 WSL 的行程名**

```python
tools/roster.py:62   IDENTITY_ENDPOINTS = ('relay', 'sessionleader', 'init')
```

`relay` 與 `sessionleader` 是 **WSL2 的 `/init` 產生的行程**——WSL 的 Relay 是 subreaper，
**孤兒會被它收養而不是掛到 pid 1**。本 repo 實測過這件事（`session-workflow/issues/65`）。

**在原生 Linux 上** `init` 那一項會接住（systemd 是 pid 1）。
**在 macOS 上不會**：終端的祖先是 `launchd`，**它不在清單裡**，
於是一個孤兒會被分類成 `unaffiliated`（該安靜）而不是 `orphaned`（該說話）。
**那個方向的錯是靜默的。** 移植到 macOS 要加 `'launchd'`，並補一條測試。

### 8.2 **`CLIENT_COMMS` 決定了「誰算是一個 client」**

```python
tools/roster.py:61   CLIENT_COMMS = ('claude', 'codex')
```

歸屬是**從行程祖先鏈往上找這兩個名字**。所以：

- **client 的執行檔名字換了，整套歸屬會安靜地失效**（每個 session 都變成 `orphaned`）。
- **這也是為什麼「poller 啟動 client」那種架構不相容**：那時 client 是 poller 的**後代**，
  方向反了。見 `cross-session-decisions.md`「票是被拉的，不是被推的」。

---

## 9. 裝好之後怎麼確認它真的活著（照順序跑）

```bash
# ① 角色與槽位算得出來
./tools/roster.py                      # 應該印出四個槽位與在跑的 session
./tools/session_role.py --role-only    # 應該印出 decider 或 implementer，並說明依據

# ② hook 真的被載入（最容易漏的一格）
#    開一個新 session，看開場有沒有出現 session_start_brief 的輸出。
#    沒有出現 = ①② 兩層都白裝。

# ③ 槽位認領是原子的
./tools/telegram_watch.sh              # P4 之後唯一還要掛的長駐行程（通知管道）
./tools/roster.py                      # 那一槽應該有主人 + watcher

# ④ 閘門會擋
#    建一張指名給自己的票、commit，然後試著結束回合 —— 應該被擋下來並印出票號。

# ⑤ 一致性檢查器
python3 tools/check_queue.py           # exit 0，且印出 rows 數

# ⑥ 協定測試（如果帶了 tests/）
pytest -q tests/test_session_slots.py tests/test_stop_gate_slots.py tests/test_roster_displays_client_identity.py
```

**② 是最常漏的一格，而它的失敗是靜默的**——所有腳本都在、都能手動跑，
但沒有人在開場與回合結束時執行它們，**於是協定看起來裝好了，實際上沒有任何自動行為。**

---

## 10. 最小可用子集：如果只想要「票」不想要「槽位」

**可以，而且省掉大部分複雜度。** 票的部分只需要：

```
tools/new_issue.sh      原子配票號
tools/check_queue.py    一致性檢查
tools/inbox_scan.py     找指名給某位址的票
tools/protocol_ref.py   票住在哪條 ref
.scratch/ 的結構
CLAUDE.md 的標記塊（只留收尾路由與只列不裁兩條）
```

**放棄的是**：自動送達（沒有 `stop_gate.sh` 就沒有人提醒你有票）、
在崗判定（沒有 `roster.py` 就不知道誰在）、原子槽位認領。
**換來的是零 hook 接線、零行程樹推導、零 WSL 假設。**

**判準**：**只有一個 session 在跑的時候，槽位那一半買不到任何東西。**
本 repo 需要它是因為同時有三到五個 session 在同一個 repo 上工作。

---

## 11. 種子交付物規格（2026-08-11 使用者定案，**要包的時候照這一節做，不要重新推導**）

### 11.1 使用者已經回答的兩個問題

| 問題 | 答案 | 連帶影響 |
|---|---|---|
| **目標機器的 OS** | **WSL2** | **§8.1 那個缺陷不必處理**——`IDENTITY_ENDPOINTS` 的 `relay`／`sessionleader` 正是 WSL2 的行程名。**但那一節要留著**，因為下一台機器可能不是 |
| **要不要帶 DB 守衛** | **不帶** | 使用者的理由：「SQLite 是這個 repo 專用，其它專案不一定用得到」。見 11.2 的三個連帶效果 |

### 11.2 不帶 DB 守衛的三個連帶效果（都量過）

**① 種子只接兩個 hook，不是三個。**

```
SessionStart  →  tools/session_start_brief.sh     要
Stop          →  tools/stop_gate.sh               要
PreToolUse    →  tools/kill_guard.sh              不要（就是 DB 守衛那個）
```

**這讓 §1 的合併風險小一半**——`PreToolUse` 是同步阻擋、會與目標專案既有的 hook 排隊，
而 `SessionStart`／`Stop` 只是各自印東西。

**② §6 的「必須換掉」從五處縮到三處**：

```
tools/session_start_brief.sh   COACH.md            → 換成目標專案的領域規則書，或整句刪掉
tools/needs_reverify.sh:48     豁免清單三個檔名      → 換成目標專案的（見 11.5）
tools/inbox_watch.sh           註解裡的 planner      → 改字即可
（tools/kill_guard.py            不帶）
（tools/statusline.py             不帶）
```

**③ 有一個測試檔真的會斷，而它只有一個**（重數：`grep -ln "import kill_guard" tests/`）：

| 檔案 | 怎麼引用 | 處理 |
|---|---|---|
| `tests/test_rule_hit.py:27` | **真的 `import kill_guard`**，用 `kill_guard.Protected` 與 `LOG_PATH` | **不要整檔排除**——`rule_hit.py` 是核心工具（稽核軌跡），它需要自己的測試。**只拿掉依賴 kill_guard 的那幾條**，留下驗 `rule_hit` 契約的部分 |
| `tests/test_documented_tools_can_actually_be_run.py:10` | 只在 docstring 裡 | 無害 |
| `tests/test_gate_sees_a_slot_that_just_fired.py:177` | 只在註解裡 | 無害 |

**這一格寫下來的理由**：不寫的話，打包的人會在跑測試時撞到一個 import 錯誤，
然後**最省事的反應是把整個 `test_rule_hit.py` 排除掉**——而那會安靜地拿掉一個核心工具的唯一守衛。

### 11.3 交付物的檔案樹

```
seed/
  tools/
    inbox_watch.sh  roster.py  stop_gate.sh  stop_gate_turn.py
    session_start_brief.sh  session_role.py  list_claude_sessions.py
    inbox_scan.py  protocol_ref.py  rule_hit.py  watcher_standdown.py
    new_issue.sh  check_queue.py                      ← 13 個核心（§2.1）
    needs_reverify.sh  verify_head_guard.sh            ← 選配，帶
    telegram_watch.sh  telegram_parse.py  notify.sh    ← 選配，帶但預設關閉（見 11.5）
  tests/
    armed_watcher.py  scratch_tree.py  fake_client.py  ← 3 個 helper，非測試但必要
    test_*.py                                          ← 協定測試，扣掉 kill_guard 那兩檔
    （不含 conftest.py —— 見 §4.3 的量測）
  docs/agents/
    cross-session-decisions.md  decider-role.md  issue-tracker.md
    triage-labels.md  README.md  PORTING.md（這一份）
    domain.md                                          ← 只留結構，內容清空
  scratch-skeleton/
    QUEUE.md              ← 只有「冷啟動接手」段，待辦表清空
    QUEUE-archive.md  WATCHER-STANDDOWN.md  rule-hits.log   ← 空檔
    _template/issues/01-example.md                     ← 票的範本（示範前兩行的 header）
  claude-md-block.md      ← §5.3 的標記塊，含 `v1`
  settings-fragment.json  ← 只有要 append 的兩筆 hook，不是完整檔案
  install.sh              ← **不存在，要寫**
  INSTALL.md              ← **不存在，要寫**
  tests/test_protocol_block_is_intact.py  ← **不存在，要寫**（§5.3 的守衛）
```

### 11.4 三個還不存在的東西，以及它們各自承重什麼

| 要寫的 | 為什麼它不能用手工代替 |
|---|---|
| **`install.sh`** | `settings.json` 是**合併不是複製**：append 到既有陣列、不動 `statusLine`、`worktree.baseRef` 只在目標沒有 `origin` 時才設。**手工做這件事就是汙染的來源**，而且錯了不會有訊號。**它是 configuration migrator，不是便利腳本**（2026-08-11 採納外部複審的建議，見 `docs/report/multi_session_architecture_recommendations.md` §6 與裁決端評估的第五節），所以五條要求：**Idempotent**（重跑不會 append 重複 hook）、**Detectable**（安裝失敗要有明確訊號）、**Non-destructive**（不覆蓋既有設定）、**Version-aware**（認得 protocol block 的 `v1`／`v2`）、**Auditable**（印出它改了哪些設定）。另外要有 **`install.sh --check`**：只檢查不修改 |
| **`INSTALL.md`** | 要把 §9 的六步排成順序，**並把第 ② 步（hook 有沒有真的被載入）標成第一個必須人工確認的步驟**——它最容易漏，失敗又最靜默 |
| **`test_protocol_block_is_intact.py`** | §5.3 說「可以有守衛」而那條守衛還沒寫。斷言標記存在、且塊內容與包裡的版本相同；**不同就大聲失敗讓人刻意決定**，而不是安靜漂移。**`v1` 那個版本號就是給它比對的** |

### 11.5 其餘的預設值（不必再問）

| | 預設 | 理由 |
|---|---|---|
| Telegram | **帶，但沒有 token 就安靜不啟動** | 三個檔案彼此獨立，帶著不花成本；`TELEGRAM_BOT_TOKEN`／`TELEGRAM_CHAT_ID` 放 `.env` |
| 槽位數 | **3 個實作端 + 1 個裁決端** | 與本 repo 相同。**改數目要一起改 `check_queue.py` 的合法 `Owner:` 清單** |
| `needs_reverify.sh` 的豁免清單 | **只留 `.scratch/` 與 `docs/`** | 目標專案的根目錄 `.md` 要它自己加，而 `INSTALL.md` 要寫明**那是一次判斷不是照抄**——本 repo 的 `README.md` 刻意不在清單裡，因為有三個測試讀它的內容 |
| 領域規則書的名字 | **不預設**，`session_start_brief.sh` 裡那一句直接刪掉 | 留一個假名字比沒有名字糟：它會指向一個不存在的檔案 |

### 11.6 驗證的分工——**這一格要先講清楚，不要等交付之後才發現**

| 誰驗 | 驗什麼 | 怎麼驗 |
|---|---|---|
| **打包的 session** | 種子在一棵 `/tmp` 的丟棄式 git repo 裡跑完 §9 的 ①③⑤⑥ | 貼實際輸出，不是「應該會過」 |
| **只有目標機器能驗** | **§9 的 ②（hook 有沒有真的被載入）與 ④（閘門會不會擋）** | 在那台機器開一個**新** session，看開場有沒有出現 brief 的輸出 |

**② 不能在打包端驗，因為它問的是「那台機器的 harness 有沒有讀到那份 settings」**
——而那是安裝的結果，不是檔案的性質。**所有腳本都在、都能手動跑，
而沒有人在開場與回合結束執行它們**，是這整件事最可能的失敗形狀。
