# session-workflow

**多個 AI coding session 怎麼在同一個 repo 上一起工作**，而不互相覆蓋、
不把結論留在會消失的對話裡、不在沒有人注意的時候安靜地失敗。

它 2026-08-06 起在一個自行車訓練專案裡撞出來，2026-08-15 裝進一個 Godot 專案時
被逼著把「協定」與「領域」分開，2026-08-16 拆成這個 repo。

## 它是什麼形狀

```
票是檔案          .scratch/<feature>/issues/NN-<slug>.md，第 1–2 行是 Status: / Owner:
傳輸是 git        沒有伺服器、沒有 daemon、沒有訊息佇列
送達是 hook       Stop hook 在你想結束回合時讀收件匣，有票就擋住你
身分是行程        祖先鏈裡最近的 client 行程，不是任何註冊表
```

**沒有任何一個常駐行程。** 這是它 2026-08-15 之後的形狀——先前有四個常駐 session、
三個槽位、`inotifywait` 等票，那些全部刪掉了，而協定的能力沒有變少。

## 從哪裡開始讀

| 你想知道 | 讀 |
|---|---|
| 東西怎麼流動、為什麼是這個形狀 | `docs/agents/ARCHITECTURE.md`（只在協定原始碼 repo 裡，不隨協定投放） |
| 裝到我自己的 repo | [`docs/agents/INSTALL.md`](docs/agents/INSTALL.md)，然後 `./install.sh <你的 repo>` |
| 有哪些設定鍵、消費者要寫什麼 | [`docs/agents/protocol-config.md`](docs/agents/protocol-config.md) |
| 裁決端這個角色怎麼運作 | `docs/agents/decider-role.md`（同上，只在原始碼 repo 裡） |
| 票怎麼開、`Status:` 有哪些合法值 | [`docs/agents/issue-tracker.md`](docs/agents/issue-tracker.md)、[`triage-labels.md`](docs/agents/triage-labels.md) |

## 裝它

```bash
./install.sh /path/to/your-repo          # 安裝或更新：兩者是同一條指令
./install.sh /path/to/your-repo --dry-run # 先看會改什麼
```

### 第 0 步：讓一個什麼都還沒裝的 repo 找得到這裡

**一個還沒投放過的 repo，它的 session 沒有任何方式知道協定在哪**
——`tools/.protocol-version`（記著上游路徑的那個檔案）是投放**之後**才存在的。

所以要有一行住在**使用者層級**、每個 repo 都會載入的地方（`~/.claude/CLAUDE.md`）。

**這一段不需要你記得**：`install.sh` 每次都會檢查那個檔案有沒有指向這套協定，
沒有就把下面這段連同你這台機器上的實際路徑印出來。**貼一次就好，之後不再出現。**
（它幫的是**下一個** repo——你能跑投放就表示你已經找到協定了。）

**投放不會替你寫那個檔案**：使用者層級的檔案會套到你每一個 repo，
而這個 repo 對「一個設定悄悄套到所有 session」記過一次代價
（`CLAUDE.md`：不要把 `SESSION_ROLE` 寫進 `.claude/settings.json` 的 `env`）。

```markdown
## 跨 session 工作流協定（所有 repo 共用）

協定 repo：`<協定 repo 的絕對路徑>`

- **這個 repo 還沒裝過** → `cd` 到協定 repo，跑 `./install.sh <這個 repo 的絕對路徑>`
  （先 `--dry-run` 看會改什麼）。安裝與更新是同一條指令。
- **已經裝過、想知道是不是舊的** → 在本 repo 跑 `./tools/needs_reinstall.sh`
  （`exit 0` 最新、`exit 1` 舊了並印出要跑的那一行）。
- 裝完之後怎麼用：`docs/agents/TOOLS.md`（工具索引）。
```

**它只在兩個時刻有用**：第一次安裝，以及上游被搬走的時候。
之後 `tools/.protocol-version` 自己記著上游路徑。

投放之後消費者只需要做兩件事，而 `install.sh` 會把它們印出來：
寫一份 `.protocol.json`（你的 repo 叫什麼、守什麼），以及註冊 hook。

**`tools/` 底下的檔案不要改。** 下一次投放會覆蓋掉它們，而那個覆蓋是靜默的。
需要不同的行為就去改設定；設定表達不了的，就是上游的一張票。

## 2026-08-16 之前的歷史不在這裡

**在 `~/20260223-FTP-trainning`。** 那是它長出來的地方，而它沒有要消失。

- 工具的 docstring 裡到處是 `session-workflow/issues/77` 這種引用——**指的是那裡的
  `.scratch/session-workflow/issues/`**，那個目錄有 94 張票，是這套協定的推理紀錄。
- `git log -- tools/` 的 224 個 commit 也在那裡。

**票與 commit 刻意沒有搬過來，也沒有複製一份。** 複製一份凍結的檔案，
就是那個 repo 已經付過錢的失敗形狀：一份沒有讀者、只有編輯者的拷貝，
最後會安靜地與真相分岔。**留下會自己更新的那一份。**

## 它自己是自己的第一個消費者

這個 repo 用它自己的閘門跑它自己的協定：`.scratch/` 有它自己的票、
`make verify` 是它自己的守門（跑 pytest）、hook 也真的掛著。

**那不是為了好看。** 協定的預設值就是這個 repo 的值，所以**預設值每天都在被執行**
——一組沒有人執行的預設值，與沒有預設值一樣危險，只是它看起來像有。
