# 安裝與更新

協定是從協定 repo 投放到消費者 repo 的。安裝和更新是同一件事，跑的是同一條指令。

## 0. 一個什麼都還沒裝的 repo，怎麼找得到協定

記錄上游路徑的 `.git/session-workflow/version` 要投放**之後**才會出現。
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
- macOS：**目前不支援**。依賴檢查會過，但 `.protocol/tools/roster.py`、`.protocol/tools/lib/session_role.py` 直接讀 `/proc`，macOS 沒有。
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

安裝會把上游 HEAD 的 MANIFEST 投放集解開到
`${XDG_DATA_HOME:-$HOME/.local/share}/session-workflow/<sha>/`，以 `.protocol-core` 標記版本目錄，
再原子替換目標端 `.protocol` 絕對 symlink。協定檔留在版本目錄，不再複製進消費者的 `tools/` 或 `docs/agents/`。 <!-- mount-literal: 消費者實體目錄，不再複製 -->
同版本重裝會沿用快取；快取遺失可重新解開。

版本鎖寫在 `git rev-parse --path-format=absolute --git-common-dir` 下的 `session-workflow/version`：
第一行是 SHA，第二行是 `# 上游：<path>`，worktree 與主樹共用。
安裝器移除 `.protocol` 的 Git 追蹤，在 `.gitignore` 補上 `/.protocol`、`.scratch/rule-hits.log`、`.env.notify` 與 `.protocol.local.json`，整行已存在就不再加。
安裝與升級都會印出「新版有、你還沒寫的欄位」與退場欄位警告（只讀，不改 `.protocol.json`／`.protocol.local.json`），見 [欄位登記](protocol-config.md)。
已追蹤的 log 只提示自行 `git rm --cached .scratch/rule-hits.log`。

從複製模式遷移時，安裝器優先讀新位置的鎖，沒有才讀舊 `tools/.protocol-version`。 <!-- mount-literal: 舊版本鎖的歷史位置 -->
以舊 SHA 的 MANIFEST 投放集為界：與那個版本逐位元組相同的實體檔刪除，
改過的保留並列出 `與上次投放不同，沒有刪：<rel>`。只移除變空的目錄；不在舊投放集的消費者檔案保留。
舊 `tools/.protocol-version` 一併移除；舊版本無法辨認時不刪任何東西，印出原因。 <!-- mount-literal: 舊版本鎖的歷史位置 -->
`--dry-run` 只預告各步驟，不寫目標、版本快取或鎖檔。

skill 與 `.claude/agents/*.md` 以相對 symlink 經由 `.protocol` 讀取。 <!-- mount-literal: 消費者實體 agents 目錄 -->
舊格式 skill 連結會換到新目標，其他衝突只回報。
安裝器保留消費者 hook 的 matcher、timeout 與其他權限設定，補入協定 hook，
並把版本快取根目錄的絕對路徑加到 `permissions.additionalDirectories`，已有不重複。

Claude hook 指令以 [settings-hooks.json](settings-hooks.json) 為準。安裝器按工具名辨識舊的
`bash tools/<工具>.sh`、`bash .protocol/tools/<工具>.sh` 與帶前綴的指令，原地升級為現行寫法，
保留消費者的 matcher 與 timeout；更新時直接重跑安裝器。

`new_worktree.sh` 會把主樹未追蹤的 `.protocol` 掛載連結帶入新 worktree，
指向建立當時的同一個絕對版本目錄；協定 repo 已追蹤的 `.protocol -> .` 由 Git 簽出。
Claude 內建 worktree 沒有這個連結時，hook 先選 cwd 的 `.protocol`，不存在才從
Git common dir 找主樹的 `.protocol`；整條指令只執行工具一次，保留 exit 2 的擋下語意。
協定 repo 的 `.claude/settings.json` 同步 hooks 範本，因為安裝器拒絕投放到自己。

## 從複製模式遷移到 core 掛載

其他機器在發佈 clone 完成 `git pull --ff-only` 後，依下表遷移。
可將 [通用遷移提示詞](core-migration-prompt.md) 的 `<協定 clone 路徑>` 與 `<下游 repo 路徑>`
換成本機路徑，交給下游 session 執行；完整指令與失敗分支以該提示詞為準。

| 步驟 | 驗收 |
|---|---|
| 前提檢查 | 發佈 clone 乾淨且 HEAD 等於 `origin/main`；下游乾淨、PUSH 結束、所屬服務已停，記錄來源 SHA、下游 PRE 與原服務名。 |
| `install.sh <下游> --dry-run` | exit 0；目標、快取、鎖都未寫入；逐項確認移除範圍與保留項，保存「移除後會失效的引用」「可能殘留的協定測試複本」輸出。 |
| `install.sh <下游>` | exit 0，符合預告；檢查 diff 並提交安裝變更。修改過的舊投放檔會保留，不能當作自動完成遷移。 |
| 掛載檢查 | `.protocol` 指向帶 `.protocol-core` 的本機版本快取，`protocol_core.py lock-read .` 的 SHA 與上游路徑一致，`needs_reinstall.sh` exit 0。 |
| 設定存在性 | `.claude/settings.json` 每條 hook 與 statusLine 引用的 `.protocol/…` 路徑均存在；只檢查存在，不執行 hook 或 statusLine。 |
| 消費者舊引用 | 逐項處理安裝器回報：自有工具保留，已移除的協定工具改成掛載內實際位置，疑似上游測試複本比對內容再決定；提交修正。不確定就回報。 |
| 下游 `make verify` | exit 0；若失敗，以 PRE 的獨立 worktree 比對，列出遷移造成與既有錯誤。 |
| 冒煙測試 | §4 三條指令 exit 0；新建 detached worktree 有同版掛載，清理不用 force；有票才跑 `push_one.sh … --dry-run`，exit 0。只恢復原本在跑的下游服務並確認 status。 |

每步保存 exit code 與 log，任一驗收不符就停止後續遷移並回報；保留現場，由使用者決定回復。
安裝器的引用清單是候選項，不能批次替換；歷史紀錄與消費者自有工具保留。
最後回報 PRE、安裝後 HEAD、來源 SHA、各步驗收、提交、保留／刪除理由及未處理項目。

## 2. 在消費者 repo 裡更新

在消費者執行 `python3 .protocol/tools/internal/protocol_core.py lock-read .` 可讀到 SHA 與上游路徑，
到該上游執行同一條 `./install.sh <consumer>` 即可切換掛載版本。上游的投放路徑有未提交變更時會拒絕安裝。
消費者自己的 `.protocol.json`、`CLAUDE.md` 與票仍在消費者 repo。

掛載版工具在未指定 `PROTOCOL_REPO_ROOT` 時從 cwd 的 Git repo 尋找消費者；
不在 Git repo 內會 exit 2 並說明無法判定服務對象。跨目錄呼叫可明確設定 `PROTOCOL_REPO_ROOT`。
`auto_reinstall.sh` 發現落後上游、沒有在飛的 PUSH 棒且棒的狀態目錄可讀時，
會自動執行安裝器切換掛載點與版本鎖；消費者主樹有未提交改動也可更新。
上游有 `verified` ref 時，裝的是 `verified` 那個 SHA（`install.sh --sha <verified>`），不是上游 HEAD——
推翻 issues/545 Decision 2「HEAD 要等於 verified 才裝」，因為開發中的 master 幾乎總是領先 `verified`，那個條件幾乎不成立。
版本鎖已經是 `verified`、或 `verified` 是版本鎖的祖先時什麼都不做，**永不降版**。上游沒有 `verified`（遠端 release clone）時照舊裝 HEAD。
`install.sh --sha <rev>` 會從該 commit 以 git 讀所有寫進消費者的輸入（版本目錄、hook 清單、`.protocol.json` 骨架），不讀工作區，所以也不檢查來源端未提交變更。
自動重裝的 30 分鐘節流戳記是每個 repo 一個（`reinstall-<scope>.stamp`），協定 repo 自己的收尾不會讓消費者被跳過。
更新前主樹乾淨、更新後有變更時才以 `chore: reinstall protocol <short>` 提交一次
（正常掛載更新不產生 Git 變更；第一次從複製模式遷移會產生）。原本不乾淨則不提交，
列出留下的變更讓消費者處理。成功後執行 `protocol_core.py gc`，有刪除才轉印輸出；
GC 保留最新兩版、有消費者釘選或有行程在用的版本。

`push_driver`、`board_serve`、`trunk_verify`、`decider_loop` 在原有檢查週期偵測主樹 `.protocol` 指向改變，
等手上子行程結束後從新掛載點重新執行，保留原本的截止時間。
`telegram_watch`、`remote_chat`、`board_hub`、`import_issues` 沒有自動重新載入，繼續用原版本，
直到 `SERVICES_FOR` 期滿或手動重啟；舊目錄由 GC 的行程使用檢查保護。

已知風險：`gc` 不拿 materialize 的鎖；跨消費者同時 materialize 與 `gc` 可能競爭
（含 `.<sha>.xxx` 暫存目錄被算進版本）。目前接受現況，尚未造成可指名的代價，不開票。

## 3. 裝完後設定消費者 repo

repo 共用設定放 `.protocol.json` 並提交；本機調參可另建主樹 `.protocol.local.json`（安裝器已把它加進消費者 `.gitignore`，但不會建立這個檔）；可用鍵與合併方式見 [本機操作參數覆寫](protocol-config.md#本機操作參數覆寫)。

首先填好消費者 repo 根目錄的 `.protocol.json`。安裝時產生的骨架刻意不寫
`protected_paths`、`protected_paths_reason`、`document_exemptions` 這三個鍵：鍵不存在時，
工具會退回協定中性的內建預設值（例如 `protected_paths` 預設為空）。這個 repo 需要保護哪些檔案，就自己把這三個鍵填上。
**`protected_paths` 比對的是 basename，不是路徑**：`["saves"]` 擋得住 `rm -rf saves`，
但擋不住 `rm -f saves/world.dat`。各設定鍵的說明見 [`.protocol/docs/agents/protocol-config.md`](protocol-config.md)。

> **升級提醒（既有消費者）**：既有專案（包含 `FTP-trainning`）升級到此版協定前，須先於各自的 `.protocol.json` 補齊 `document_exemptions`、`protected_paths`、`protected_paths_reason`、`product_features`、`worktree_links`、`domain_doc_note`，避免升級後因內建預設改為協定中性值而失去原有專案設定。

消費者 repo 還必須提供一個叫 `verify` 的指令，讓協定的驗證閘門可以包住它。

協定工具的執行權限來自版本目錄中的 Git archive；消費者不需把協定工具加入自己的 index。

建議在消費者 repo 根目錄建立 `.ignore`（或 `.rgignore`）並寫入 `.scratch/`，讓 `rg`、Claude Code、Codex、VS Code 預設搜尋程式碼時跳過歷史票紀錄，避免佔用 context；git 追蹤、明確讀檔、`board.py` 與 `check_queue.py` 均不受影響。安裝器結尾的檢查清單會唯讀檢查這項並印出提醒，不會自動建立或修改該檔。

## 4. 安裝後冒煙測試

在消費者 repo 裡執行安裝結尾印出的三條指令，三條都應該是 exit 0：

```bash
./.protocol/tools/board.py && python3 .protocol/tools/check_queue.py && ./.protocol/tools/roster.py
```

安裝器會補上不存在的 `.scratch/QUEUE.md` 與 `.scratch/QUEUE-archive.md`，既有內容保留。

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

其他電腦直接 clone 發佈 repo：

```bash
git clone <發佈 repo 的網址> <路徑>
<路徑>/install.sh <repo>
```

接著照 §0–§4 完成那台電腦上 repo 的安裝與設定。之後要更新，就在 clone 裡執行 `git pull`，
再對消費者執行同一條 `install.sh`，掛載會切到新版。版本快取與鎖檔仍放在該機器本地，不進消費者 Git。
