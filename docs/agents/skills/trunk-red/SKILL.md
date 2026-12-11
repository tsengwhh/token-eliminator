---
name: trunk-red
description: trunk 紅（trunk_verify 報紅、看板「✗ trunk 紅」、使用者貼來紅燈報告、Stop 閘門說 trunk red）或收到累積 flake 告警時，判定 flake 或真紅、開票或更新既有票、確認驗證者存活。
---

# trunk 紅：判定與開票

`trunk_verify.sh --watch` 報紅之後，裁決端照這份做；收到累積 flake 告警則直接走文末的告警分支。規則（只有驗證者報、只有裁決端開票、各棒不修別人的紅）
在 [`integration.md`](../../integration.md)〈master 紅了〉；這份是**怎麼做**。
各 agent 的 skill 目錄用相對 symlink 指到這個目錄（`issues/320`）。

**完成的判準：紅燈已消退，或看板的紅已有人接（一張未結票的票頭有 `Red: <culprit 前 7 碼>`）；flake 告警則已開票或在既有未結票追加次數並提交；兩個分支都須確認 `./.protocol/tools/services.sh status trunk_verify` 是「活著」。**

## 步驟

1. **查表**：驗證者已自動確認的 `trunk flake` 走綠燈分支，機制與紀錄見 [`integration.md`](../../integration.md)〈預設路徑〉，單跑設定見 [`protocol-config.md`](../../protocol-config.md) 的 `trunk_flake_rerun`。確認未通過或未啟用時仍可能報紅，收到紅燈才繼續本程序。
   若 `decider_loop` 印「等驗證完成再決定開不開票」，先交給它的有界等待，開票時機見 [`integration.md`](../../integration.md)〈master 紅了〉；收到 `red-` 事件就繼續以下查表，不另起一輪等待。
   跑 `./.protocol/tools/trunk_red_report.py`——印出 culprit、紅的測試、失敗輸出的區段、culprit 動了哪些檔，以及紅的測試單跑 3 次的 exit code（`--reruns N` 改次數）。若印「沒有紅」，直接到第 4 步確認驗證者存活。
2. **判定**：
   - culprit 只動文件與票 → 先懷疑 flake（bisect 只停在第一個紅的 commit，不代表那個 commit 弄壞了什麼）。
   - 單跑 3 次都綠 → **可能是負載下的 flake**，從失敗輸出找根因。報告的單跑在 culprit 的暫存樹上跑，另在主樹補跑一次（`master 上：exit=`）；兩者都不等同驗證者在固定 tip 的自動確認，不能據此手動推進 `verified`。常見形狀：測試裡的短逾時在平行負載下被吃掉；起子行程後還沒 exec 就去讀它的狀態。
   - 單跑也紅 → 真的紅：culprit 就是它，票的 Decision 是修或 revert。
3. **開票**：`./.protocol/tools/new_issue.sh <feature> <slug> push`，填：
   - `Red: <culprit 前 7 碼>`：看板「有人接」只認未結票的這個票頭，與 culprit 雙向前綴比對；多張符合時取票號最小的。內文提到 culprit 不算。
   - `Priority: 高——trunk 紅（culprit <前 7 碼>）`；`Agent:` 依使用者當時的指定；`Level:` 依 [issue-tracker 的 Level 表](../../issue-tracker.md) 判定，完整開票程序依 [open-ticket](../open-ticket/SKILL.md)。
   - 前提查證：紅的測試、失敗輸出裡的斷言幾行、單跑 3 次的結果、根因。
   - flake 票的驗收：有界負載下修前／修後各 10 輪（負載與迴圈都包在 `timeout` 裡），重現不到就照實寫。
   - 明確不要做的：retry／rerun 外掛、`flaky` 標記、調平行參數。
4. **提交與確認存活**：`check_queue.py && git add <票> && git commit ...`，然後 `./.protocol/tools/services.sh status trunk_verify` 確認活著；沒在跑才執行 `./.protocol/tools/services.sh start trunk_verify`。指定服務與整組啟停的差別見 [`tools.md`](../../tools.md) 的 `services.sh` 說明。 若服務活著、日誌顯示「讓路給整合」，依 [`integration.md`](../../integration.md)〈整合與 trunk 驗證互相讓路〉核對等待上限。watch 報紅後會繼續等 master 前進；若日誌顯示「沿用 culprit」，沿用既有修紅票，
   依 [`integration.md`](../../integration.md)〈master 紅了〉核對失敗集合，不把未重發通知當成驗證者停住。
5. **交給派工器**：修紅的票不必等綠燈才派；驗證者若還在跑答案已知的驗證、拖慢修紅票整合，照 skill [`trunk-pause`](../trunk-pause/SKILL.md) 主動暫停並排好重啟；紅燈期間的派工條件見 [`integration.md`](../../integration.md)〈自動派工〉。下一個 tip 驗綠後恢復一般派工。

## flake 告警（decider_loop 的 `flake-` 回合）

驗證者已確認為 flake；收到累積告警後，直接照第 3 步開 flake 票。
前提查證貼同一 verifier state 目錄 `flakes.tsv` 裡該 node id 的各行，票內文含完整 node id。
開票前先找未結票的內文是否已含這個 node id：有就只在那張票底部追加一行累積次數並提交；
沒有才開新票。只是順帶提及（例如別張票的 Resolution 記為未解、交給驗證者判斷）的票不算，那張票不會去修它。這個分支不必跑 bisect 或再判定，沿用第 3 步的 flake 驗收與「明確不要做的」。
告警中的最近 tip 是紀錄線索；綠燈告警開的票無須填 `Red:`（該欄位只供當前紅燈的 culprit）。
完成開票或追加次數後，照第 4 步提交與確認驗證者存活。告警的排程、成功與重試語意見 [`integration.md`](../../integration.md)〈預設路徑〉。
