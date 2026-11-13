# tools 分批搬遷的技能核對（2026-11-13）

關票時依 skill-upkeep 核對 474–478、483 涉及的現行文件。程式與測試證據保留在各票，這裡只記程序變化的落點。

| 變化 | 落點與結論 |
|---|---|
| internal、lib 與 roots 搬到依第一個 role 決定的目錄 | 現行 `tools.md`〈Python 工具的根目錄〉及〈工具的 fixture 與隔離入口檢查〉已寫新實址、bootstrap、copy_tool／tool_path 與無過渡豁免的角色守衛；不再複製到 skill。 |
| CLI／wrapper、參數、exit code 與兩種 root 語意 | 本批要求保持既有介面；沒有新的操作步驟、旗標或裁決判準，不另落 skill。 |
| 478、483 修正文件的協定掛載前綴 | 沿用既有掛載不變式，只修文件，不新增流程。 |
| 478 衍生的相關測試選擇缺口 | 482 已在 related_tests 的查表機制實作；不是增加人工選測試步驟，不另抄進 skill。 |
| 常駐服務搬遷後未重載 | 478 的 Decision 已記錄操作與後續討論；QUEUE 冷啟動段仍保留服務重讀議題。本輪不另裁設計。 |

關票所用 decide、close-ticket、reverse-mutation、skill-upkeep 中引用的工具路徑，逐一以 `Path.exists()` 核對均存在。close_reproduced.py 的 `--check` 與 mutate.sh 的 `--expect-red` 仍與實際介面一致，未發現需要更改 skill 的內容。

474、475 的歷史 UNMOVED 突變已由 477 退役整個過渡分支；關票前在原票寫下適用前提消失的裁決並保留原指令。476、478 的歷史待裁標題已依各票既有 Decision 更正，未改原待裁內容或另作取捨。
