# 安裝與更新

協定是從協定 repo 投放到消費者 repo 的。安裝和更新是同一件事，跑的是同一條指令。

## 0. 一個什麼都還沒裝的 repo，怎麼找得到協定

記錄上游路徑的 `.protocol/tools/.protocol-version` 要投放**之後**才會出現。
所以第一次接觸時，需要在**使用者層級**、每個 repo 都會載入的地方（`~/.claude/CLAUDE.md`）放一段指引。
那段文字在協定 repo `README.md` 的〈第 0 步〉，貼一次就好。
`install.sh` 每次執行都會檢查 `~/.claude/CLAUDE.md` 有沒有提到協定，沒有就印出要貼的那段（含這台電腦上的實際路徑）。

**投放不會幫你寫這一段。** 使用者層級的檔案會套用到你所有的 repo，
而這套協定不碰它自己以外的東西。**這段指引只在第一次安裝、以及上游被搬走時派得上用場**，
其他時候看這份文件的第 2 節就夠了。

## 依賴與平台

協定執行時需要 `python3`（≥ 3.9，只用標準函式庫）、`git`、`flock`、`timeout`；
投放本身另外用到 `rsync`（以及 `bash`）。`install.sh` 在動到目標 repo 之前會先檢查這五個，
缺任何一個，就一次列出所有缺的項目並附上平台提示，然後 exit 2；加了 `--dry-run` 也一樣（`issues/247`）。
它**不會**幫你安裝任何東西。

- Debian／Ubuntu：`apt install util-linux coreutils rsync python3`
- macOS：**目前不支援**。依賴檢查會過，但 `.protocol/tools/roster.py`、`.protocol/tools/session_role.py` 直接讀 `/proc`，macOS 沒有。
  安裝依賴可參考 `brew install flock coreutils rsync python`；coreutils 提供的 `timeout` 叫 `gtimeout`，
  要自己用 alias 或 link 接成 `timeout`；協定沒有相容層。
- Windows：只支援 WSL。

什麼時候改寫成單一執行檔（Go）：出現沒有 `python3`、或是 macOS 上的消費者時（`issues/172`）。

## 1. 安裝（或更新）

在協定 repo 裡執行：

```bash
./install.sh /path/to/consumer
```

想先看會改哪些檔案、但不寫入任何東西，就加上 `--dry-run`：

```bash
./install.sh /path/to/consumer --dry-run
```

投放會在目標端 `.gitignore` 補上 `.scratch/rule-hits.log` 與 `.env.notify`（已有的整行不重複加）；
`--dry-run` 只印出缺少的行。若 log 已被 Git 追蹤，安裝器只會提示，請自行執行：

```bash
git -C <target> rm --cached .scratch/rule-hits.log && git -C <target> commit -m "stop tracking rule-hits.log"
```

之後再跑一次同一條指令就是更新：它會重新投放上游清單上的檔案，沒有另外的「更新」指令。

Claude hook 指令以 [settings-hooks.json](settings-hooks.json) 為準。安裝器按工具名辨識舊的
`bash tools/<工具>.sh`、`bash .protocol/tools/<工具>.sh` 與帶前綴的指令，原地升級為現行寫法，
保留消費者的 matcher 與 timeout；更新時直接重跑安裝器。

消費者 worktree 的 `.protocol` 由每條 hook 的前綴補上，不靠 `.worktreeinclude`。
連結指向主樹的 `.protocol`，主樹換版後 worktree 會跟著換。
維護 hook 時，每條指令都保留共同前綴：session 中途進入 worktree 也需要守衛；
補連結後以 `;` 接工具呼叫，讓並行補連結失敗的一方仍執行工具。
協定 repo 的 `.claude/settings.json` 要同步 hooks 範本，因為安裝器拒絕投放到自己。

更新時會用 `.protocol/tools/.protocol-version` 第 1 行的上次投放 SHA，讀取上游歷史 `MANIFEST`：
曾以單檔項投放、現在已移除且未改由目錄項涵蓋的檔案，只有內容與上次投放的版本逐位元組相同才刪除，
印出 `上游已退役，已移除：<rel>`；`--dry-run` 只印 `[dry-run] 上游已退役，會移除：<rel>`。
內容不同或歷史檔案取不到時保留，印出 `上游已退役，但目標端的內容與上次投放的不同，沒有刪：<rel>`。
沒有上次版本或上游歷史找不到該 commit（例如從發佈 clone 更新），則印 `上次投放的版本不明，跳過退役檢查`。
目錄項仍維持只列不刪；不清空目錄，也不代替消費者提交，刪除與其他投放修改一起留在工作樹。

## 2. 在消費者 repo 裡更新

`install.sh` 一定要在協定 repo 那一端執行。如果你的 session 開在消費者 repo 裡，先看
`.protocol/tools/.protocol-version` 的第 2 行，格式是 `# 上游：<path>`，那就是協定 repo 的位置。
到那個路徑底下，再對消費者 repo 跑同一條安裝／更新指令。

想知道手上這份是不是舊了，**在消費者 repo 裡就能查**，不必先跑去協定 repo：

```bash
./.protocol/tools/needs_reinstall.sh                # 讀 .protocol-version 第 2 行找上游
./.protocol/tools/needs_reinstall.sh /new/upstream  # 上游被搬走時用這個覆寫
```

`exit 0` 代表已經是最新的；`exit 1` 代表舊了，會印出落後幾個 commit，以及要在上游執行的那一行；
`exit 3` 代表答不出來（沒裝過、上游路徑不存在、上游不是 git repo，或上游找不到記錄下來的那個 SHA）。
**它只回答問題，不會自己更新。** 投放會覆蓋 `tools/`，什麼時候讓它被覆蓋，由你決定。

## 3. 裝完後設定消費者 repo

首先填好消費者 repo 根目錄的 `.protocol.json`。安裝時產生的骨架刻意不寫
`protected_paths`、`protected_paths_reason`、`document_exemptions` 這三個鍵：鍵不存在時，
工具會退回內建的預設值（fail-safe）。這個 repo 需要保護哪些檔案，就自己把這三個鍵填上。
**`protected_paths` 比對的是 basename，不是路徑**：`["saves"]` 擋得住 `rm -rf saves`，
但擋不住 `rm -f saves/world.dat`。各設定鍵的說明見 [`.protocol/docs/agents/protocol-config.md`](protocol-config.md)。

消費者 repo 還必須提供一個叫 `verify` 的指令，讓協定的驗證閘門可以包住它。

### `core.fileMode=false` 的消費者：新工具要用 `git add --chmod=+x`

`install.sh` 不會幫你 `git add`。已經追蹤的既有工具，它會直接在 index 裡補上 `+x`（`issues/210`）；
但**這次投放才第一次出現的新檔案**還不在 index 裡，它只會印出這一行：
`新檔案尚未追蹤，git add 之後要跑：git update-index --chmod=+x -- tools/<name>`（`issues/220`）。
照著那一行做，或者一開始就這樣加：

```bash
git add --chmod=+x -- tools/<name>
```

否則那支工具會以 `100644` 的權限待上一個投放週期，
直到規則書指名它的時候，`test_every_tool_the_docs_say_to_run_directly_is_executable` 才會變紅。

## 4. 安裝後冒煙測試

在消費者 repo 裡執行安裝結尾印出的三條指令，三條都應該是 exit 0：

```bash
./.protocol/tools/board.py && python3 .protocol/tools/check_queue.py && ./.protocol/tools/roster.py
```

**全新的 repo 要先建立 `.scratch/QUEUE.md`。** `install.sh` 不會建它，少了它，`check_queue.py` 會 exit 1
（`missing .scratch/QUEUE.md`）。這是 2026-11-05 在空 repo 上實測的結果，從完整 repo 或發佈分支安裝都一樣。

## 5. 讓工具被想起來：`install.sh` 會自己問這件事

**投放只是把檔案放進樹裡，不會有任何東西自動去讀它們。** 在 Claude Code 底下，
**只有消費者自己的 `CLAUDE.md` 會自動載入**；`.protocol/docs/agents/` 裡的每一份都只是連結。

所以 `install.sh` 結束前會**自己檢查目標端的 `CLAUDE.md` 有沒有提到這套協定**
（找不到這個檔案也算沒有）。沒有的話，它會把該貼的那一段**印出來**，並說明不貼會有什麼後果。
**貼好之後再投放一次，那段就不會再出現。**

**這一節不是要你記住去做某件事**，只是說明那段輸出是什麼、為什麼會出現。
把「請自行貼上」寫成文件裡的一個步驟，正是 `install.sh` 註解裡否決過的做法：
**沒貼，規則就等於不存在，而表面上一切正常。**

**它不會去改你的 `CLAUDE.md`。** 那是你自己的規則書，不在投放清單上；
而且合併一段散文和合併一份 JSON hook 清單，是兩個不同的問題。

**這也是為什麼投放最好由消費者端的 session 來跑**：那段輸出會直接落在**它自己的上下文裡**，
它當下就知道要補什麼，不必等哪天有人讀到這份文件。

依據（上游 2026-08-18）：`.protocol/tools/mutate.sh` 交付七小時後，仍有兩棒 PUSH 用規則書明文禁止的方式還原突變。
**原因不是它們不守規則，而是它們根本不知道有這支工具。**

## 6. 從 GitHub 的發佈分支安裝（其他電腦）

協定 repo 的 trunk 綠燈時，`trunk_verify.sh` 會自動切版並推上去（`origin` 的 push refspec 已經限定為 `release:main`）。手動時跑：

```bash
<協定 repo>/tools/publish_release.sh
```

其他電腦先用唯讀的 Deploy key 取得發佈 repo 的存取權（不要開寫入權限），再用發佈 repo 的 SSH 網址 clone：

```bash
git clone <發佈 repo 的 SSH 網址> <路徑>
<路徑>/install.sh <repo>
```

接著照 §0–§4 完成那台電腦上 repo 的安裝與設定。之後要更新，就在 clone 裡執行 `git pull`，
消費者開 session 時，`auto_reinstall.sh` 會接著把新版裝好。

協定只在主力機上開發；其他電腦的 clone 只拉不推。
