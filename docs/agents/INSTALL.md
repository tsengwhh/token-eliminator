# 安裝與更新

這套協定是從協定 repo 投放到消費者 repo 的。安裝與更新是同一個動作：都執行同一條指令。

## 0. 一個什麼都還沒裝的 repo，怎麼找得到協定

`tools/.protocol-version`（記著上游路徑的那個檔案）是投放**之後**才存在的，
所以第一次接觸需要一行住在**使用者層級**、每個 repo 都會載入的地方
（`~/.claude/CLAUDE.md`）。那段文字在協定 repo 的 `README.md`〈第 0 步〉，貼一次即可。

**投放不會替你寫那一行**：使用者層級的檔案會套到你的每一個 repo，
而這套協定不對它自己以外的東西下手。**它只在第一次安裝與上游被搬走時有用**，
之後這份檔案裡的第 2 節就夠了。

## 依賴與平台

協定的執行期依賴是 `python3`（≥ 3.9，只用標準函式庫）、`git`、`flock`、`timeout`，
投放本身用 `rsync`（外加 `bash`）。`install.sh` 在動到目標 repo 之前先查這五個，
缺任何一個就一次列出全部缺的、附平台提示，然後 exit 2，`--dry-run` 也一樣（`issues/247`）。
它**不會**替你安裝任何東西。

- Debian／Ubuntu：`apt install util-linux coreutils rsync python3`
- macOS：`brew install flock coreutils rsync python`。coreutils 的 `timeout` 叫 `gtimeout`，
  要自己 alias 或 link 成 `timeout`；協定沒有相容層。
- Windows：只支援 WSL。

改寫成單一執行檔（Go）的觸發條件：出現沒有 `python3` 或 macOS 的消費者（`issues/172`）。

## 1. 安裝（或更新）

在協定 repo 裡執行：

```bash
./install.sh /path/to/consumer
```

要先查看會改哪些檔案而不寫入任何東西，可以加上 `--dry-run`：

```bash
./install.sh /path/to/consumer --dry-run
```

再次執行上面的指令就是更新；它會重新投放上游清單上的檔案，不需要另一個「更新」指令。

## 2. 在消費者 repo 裡更新

`install.sh` 必須從協定 repo 這一端執行。若你現在是在消費者 repo 裡開的 session，先讀
`tools/.protocol-version` 的第 2 行：它會寫成 `# 上游：<path>`，那就是協定 repo 的位置。
回到該路徑後，再對消費者 repo 執行同一條安裝／更新指令。

**在消費者 repo 裡自己就能問**「我手上這份是不是舊了」，不必先跑去協定 repo 查：

```bash
./tools/needs_reinstall.sh                # 讀 .protocol-version 第 2 行找上游
./tools/needs_reinstall.sh /new/upstream  # 上游被搬走時用這個覆寫
```

`exit 0` 是最新的；`exit 1` 是舊了，並印出落後幾個 commit、以及要在上游跑的那一行；
`exit 3` 是答不出來（沒裝過、上游路徑不存在、上游不是 git repo、或上游不認得記下的那個
SHA）。**它只回答問題，不會自己更新**——投放會覆蓋 `tools/`，決定什麼時候被覆蓋是你的事。

## 3. 裝完後設定消費者 repo

先填好消費者 repo 根目錄的 `.protocol.json`。安裝時產生的骨架刻意不寫 `protected_paths` /
`protected_paths_reason` / `document_exemptions` 這三個鍵——鍵不存在時工具會退回內建預設
（fail-safe）；這個 repo 需要保護哪些檔案，就自己填上這三個鍵。**`protected_paths` 比對的是
basename，不是路徑**：`["saves"]` 擋得住 `rm -rf saves`，擋不住 `rm -f saves/world.dat`。
設定鍵與說明請見 [`docs/agents/protocol-config.md`](protocol-config.md)。

消費者 repo 也必須提供一個叫 `verify` 的指令，讓協定的驗證閘門可以包住它。

### `core.fileMode=false` 的消費者：新工具要用 `git add --chmod=+x`

`install.sh` 不替你 `git add`。既有、已追蹤的工具它會直接補 index 裡的 `+x`（`issues/210`），
但**這次投放才第一次出現的新檔案**還沒進 index，它只會印一行
`新檔案尚未追蹤，git add 之後要跑：git update-index --chmod=+x -- tools/<name>`（`issues/220`）。
照抄那一行，或一開始就用：

```bash
git add --chmod=+x -- tools/<name>
```

不然那支工具會以 `100644` 存在一個投放週期，等規則書指名它時
`test_every_tool_the_docs_say_to_run_directly_is_executable` 才紅。

## 4. 安裝後冒煙測試

在消費者 repo 裡執行安裝結尾印出的三條指令，三條都應該是 exit 0：

```bash
./tools/board.py && python3 tools/check_queue.py && ./tools/roster.py
```

**全新的 repo 要先建 `.scratch/QUEUE.md`**：`install.sh` 不建它，沒有它 `check_queue.py` 會 exit 1
（`missing .scratch/QUEUE.md`；2026-11-05 在空 repo 上實測，從完整 repo 與發佈分支安裝都一樣）。

## 5. 讓工具被想起來：`install.sh` 會自己問這件事

**投放只是把檔案放進樹裡，沒有任何東西會自動讀它們。** 在 Claude Code 底下
**只有消費者自己的 `CLAUDE.md` 會自動載入**；`docs/agents/` 的每一份都是純連結。

所以 `install.sh` 在結尾**自己檢查目標端的 `CLAUDE.md` 有沒有提到這套協定**
（找不到那個檔案也算沒有），沒有就把該貼的那一段**印出來**，並說明不貼會怎樣。
**貼好之後再跑一次投放，那段就不會再出現。**

**這一節不是要你記得去做什麼**——它只是說明那段輸出是什麼、為什麼會出現。
把「請你自己貼」寫成一個文件步驟正是 `install.sh` 註解裡否決過的形狀：
**沒貼就是規則不存在，而它看起來一切正常。**

**它不會去改你的 `CLAUDE.md`。** 那是你的規則書，不在投放清單上；
合併散文與合併一份 JSON hook 清單不是同一個問題。

**這也是為什麼由消費者端的 session 來跑投放比較好**：那段輸出會落在**它自己的
上下文裡**，它當場就知道要補什麼，而不是等某個人日後讀到這一份文件。

依據（上游 2026-08-18）：`tools/mutate.sh` 交付七小時之後，兩棒 PUSH 仍然用一個
規則書明文禁止的方式還原突變——**成因不是它們不守規則，是它們不知道那支工具存在。**
