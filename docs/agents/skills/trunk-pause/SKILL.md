---
name: trunk-pause
description: 主動暫停 trunk 驗證者——trunk 紅著、驗證者還在用全套跑答案已知的驗證（二分、驗仍含 culprit 的新 tip）佔資源並拖慢修紅票的整合；要修的東西是驗證者自己依賴的（trunk_verify.sh、.protocol 掛載、trunk-verify 工作樹、verified、state 目錄）；或驗證者本身異常時用。判斷該不該停、停的同時排好自動重啟、做完立刻重啟。
---

# 暫停 trunk 驗證者

**驗證者的工作是回答「master 綠不綠」。答案已經知道、或它擋住了修復本身時，它跑的就只是負載，不是資訊。**
這時要主動停掉它，不要讓它把流程卡死；但**停的同一個指令裡要排好自動重啟**——
停了而沒人重啟，`verified` 永遠不前進，每一張票都關不掉，比原本的紅更糟。
規則（只有驗證者報紅、只有裁決端開票）見 [`integration.md`](../../integration.md)〈master 紅了〉；判紅與開票見 skill [`trunk-red`](../trunk-red/SKILL.md)。

**完成的判準：觸發的事做完、驗證者已重新啟動（`services.sh status trunk_verify` 是「活著」，log 正在驗新的 tip），停機那一行已寫進對應的票並提交。**

## 該停：下列任一條成立

1. **紅燈已經有人接，驗證者還在用全套跑答案已知的驗證。**
   有人接＝red 檔存在且有未結票的 `Red:` 對得上，或人已在 master 上單跑重現並開了 `Red:` 票。
   答案已知＝它在重複二分已確認的 culprit，或已有量測證明目前 tip 仍是同一組失敗。
   新 tip 尚未驗完時，僅含 culprit 不足以判定答案已知：它也可能已含修復。正常 tip 驗證保留；
   驗完後沿用 culprit 的條件與行為見 [`integration.md`](../../integration.md)〈master 紅了〉。
   紅的節點 1–`RED_NODES_MAX`（預設 200）條時（flake 確認仍是 1–20 條），驗證者自己只單跑那幾條（log 印 `二分只跑紅的 N 條節點` 或 `沿用 culprit …不跑全套`），負載小，不構成停機理由；上限覆寫方式見 [`protocol-config.md`](../../protocol-config.md) 的 `trunk_flake_rerun`。
   log 顯示走全套（`二分改跑全套`、節點超過 `RED_NODES_MAX` 或單跑逾時（log 有 `改跑全套`）、`trunk_flake_rerun` 設 `off`）時這一條才成立。
   全套每一步都要先排讓路互斥鎖，修紅票的整合可能要等它（`INTEGRATE_YIELD_WAIT`，預設 300 秒）。
   **red 檔要等二分結束才會寫。** 二分還沒跑完就停，就不會有 red 檔，派工器也就不會限制「只派 `Red:` 票」。
   所以二分還沒跑完時，只有 culprit 已經人工確認、`Red:` 票已提交，而且看板「現在可以派」裡沒有非 `Red:` 的票會被誤派，才可以停。
2. **要修的東西是驗證者自己依賴的。** 例如 `trunk_verify.sh`、`repo_lock_scope.sh`（它只在一輪結束時重讀），
   或 `.worktrees/trunk-verify`、`verified` ref、驗證者的 state 目錄。
   讓它邊跑邊被改，它的結果就不能信。
3. **驗證者本身異常**：同一個 tip 反覆重驗、持鎖超過 `TRUNK_YIELD_MAX`、log 暴增，
   或單跑綠它卻一直紅（環境問題，例如驗證樹用到別的 repo 的 venv）——它的紅已經不帶資訊。停的同時照 [`trunk-red`](../trunk-red/SKILL.md) 開票。
4. **要用舊路徑跑 `make verify` 全套，而驗證者正在跑全套。** 驗證者跑的是 `make verify-steps`，不拿 `verify_lock`，
   兩套會同時跑、互相拖慢並製造負載 flake。

## 不停

- **它只是在輪詢**（看板顯示 verified 已追上 master）：不耗資源，停了只會少一道兜底。
- **紅燈還沒有人確認 culprit 時打斷二分**：二分是唯一自動指名 culprit 的機制。
- **為了讓紅燈、閘門提醒消失，或想手動推進 `verified`。** `verified` 只由驗證者推進。
- **只為了讓一張普通票（非修紅、不碰驗證者依賴）整合快一點**：讓路鎖已經處理了，最多等 300 秒。
- **只是協定換版**（`install.sh`、auto-update 換了 `.protocol` 掛載點）：驗證者在一輪結束後自己從新掛載點重新執行，跑到一半的那輪用的舊版本目錄不會被 `gc` 刪掉。

## 步驟

1. **查表確認條件**：`./.protocol/tools/board.py` 看「合併後驗證」與「現在可以派」兩區；red 檔在
   `${XDG_STATE_HOME:-$HOME/.local/state}/claude-trunk-verify-<scope>/red`（第 1 欄 culprit、第 2 欄紅的 tip）。對不上任何一條就不停。
2. **停，並在同一個指令裡排好有上限的自動重啟**（`<REPO>` 用主樹絕對路徑；上限預設 30 分鐘，最多 60 分鐘——需要更久，代表要做的事該切小）：

   ```bash
   ./.protocol/tools/services.sh stop trunk_verify && \
   setsid nohup timeout 1900 bash -c 'sleep 1800; cd <REPO> && { python3 ./.protocol/tools/internal/watcher_standdown.py --is-down trunk_verify.sh >/dev/null 2>&1 || ./.protocol/tools/services.sh start trunk_verify; }' >/dev/null 2>&1 </dev/null &
   ```

   - `stop` 送 SIGTERM，驗證者的 trap 會收掉整個驗證 process group，不會留下孤兒 pytest；15 秒沒退出會回報失敗，那就是條件 3，開票。
   - 計時器會先問 `watcher_standdown.py`：有人刻意宣告停用（或對整組下了 `services.sh stop`），它就不重啟。
   - 只停單一服務**不會**寫 `stopped` 標記，所以 `verified` 落後時，裁決端的閘門仍會要求 start——這是故意留的兜底，**不要另外宣告停用去消音**。
3. **把斷點寫進對應的票**：在票底部加一行，寫明停了驗證者、依據哪一條、預計何時自動重啟，然後提交。
   斷點只存在對話裡，session 一死就沒人知道。
4. **做完觸發的事立刻重啟**（例如修紅票一整合完）：`./.protocol/tools/services.sh start trunk_verify`，
   再用 `status` 確認「活著」，log 正在驗新的 tip。計時器留著無害（`start` 對已在跑的服務只印「已在跑」）。
