# 本庫的註解與 docstring 判準

這份文件公開協定 repo 本身的現行檢查方式，供下游自行選用。判準來源是上游 repo 的
[`tests/test_comment_ratchet_lint.py`](../../tests/test_comment_ratchet_lint.py)；文件與測試不一致時，以測試為準。

本庫採用**非白名單註解零容忍＋docstring 行數上限**。檢查不判斷註解是否屬於歷史型內容，
也不是只禁票號或日期；歷史、事件與票號的說明放票與 `docs/`。

## 適用範圍

`is_target_code_file` 選取 `tools/`、`tests/` 下的 `.py`／`.sh`，以及根目錄的
`install.sh`、`Makefile`；其餘路徑不在檢查範圍，沒有 TypeScript 支援。
`iter_target_files` 透過 git 列出已追蹤與未被忽略的新檔；無法取得 git 清單時才遞迴找檔。

- Python 由 `scan_python_source` 用 `tokenize` 取得註解 token，整行與行內註解都檢查，字串常值中的 `#` 不算註解。
- `.sh`、`install.sh` 與 `Makefile` 走 `scan_shell_source`：只看去掉前後空白後以 `#` 開頭的整行，shell 行內註解不檢。
  掃描器將偵測到的 `cat` heredoc 本體視為資料並跳過；其他 heredoc 仍逐行掃描，沒有完整解析 shell 語法。

## 註解白名單

`WHITELIST_COMMENT_RE` 與 `is_whitelisted_comment` 接受下列開頭（`#` 後可有空白）：

| 標記 | 用途與比對方式 |
|---|---|
| `#: usage:` | 指令用法，冒號前後可有規則允許的空白 |
| `#: role:` | 工具角色，格式同上 |
| `# noqa` | lint 抑制，標記後須為字邊界，可接代碼 |
| `# type: ignore` | 型別檢查抑制，冒號後可有空白，ignore 後須為字邊界 |
| `# shellcheck` | shell 靜態檢查指示，標記後須為字邊界 |
| `# Tool import bootstrap:` | 工具載入路徑區塊的起始標記 |
| `# End tool import bootstrap` | 同一區塊的結束標記，標記後須為字邊界 |
| `# mount-literal` | 掛載字面值標記，必須在註解結尾（可有尾端空白） |

此外，只有檔案第 1 行以 `#!` 開頭的 shebang 放行。一般白名單註解在第一個 `#` 之後
不能再含 `#`，例如 `#: role: cli  # temp` 仍違規；第一行 shebang 先行放行，不受此附加檢查。

## docstring 行數

`max_docstring_lines_for` 只對 Python 設上限：

- `PROD_MAX_DOCSTRING_LINES = 3`：適用範圍內 `tools/` 的 Python 檔，每個 docstring 最多 3 行。
- `TEST_MAX_DOCSTRING_LINES = 0`：`tests/` 的 Python 檔不允許 docstring。

`scan_python_source` 用 AST 辨識模組、類別、同步或非同步函式主體第一個字串運算式，
以該語句從起始到結束的原始碼行數計算，包含引號所在行與空行。
其他位置的字串常值不算 docstring。`find_violations` 比對註解數與超額 docstring 行數；
本庫的 `test_repo_comment_and_docstring_ratchet` 傳入空 baseline，沒有既有內容豁免。

## 下游自行選用

協定不對下游程式碼執行這條檢查；投放這份文件也不會啟用 lint。下游若決定採用，
可依自己的語言與路徑設定範圍，參考 Python 只看註解 token、不掃字串常值的方式，
並用該語言的語法結構辨識文件字串；shell 的逐行掃描限制與例外也應明確記錄。
