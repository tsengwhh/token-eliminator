---
name: close-ticket
description: 關票——裁決端收到 needs-close 的票時，確認可以關、重現審票的突變、用 close_ticket.sh／close_reproduced.py 關並提交。
---

# 關票

**完成的判準：票頭是 `resolved / closed`，票尾有一節 `## 關票` 寫你獨立驗了什麼，QUEUE 三個檔案一致，已 commit。**

規則與理由在 `.protocol/docs/agents/cross-session-decisions.md`〈裁決端關票時要做的三件事〉；做完最後一筆改動的人不自己關票（CLAUDE.md〈收尾〉）。

**`decider_loop` 在跑時（`./.protocol/tools/services.sh status`），互動 session 只把票改成 `needs-close / decider / close` 並 commit，關票交給它**——
自己再跑 `close_reproduced.py` 會跟它搶同一張票：340（2026-11-02）它撞上我正在跑的突變而拒絕，接著起的 headless 回合空轉 900 秒。

## 步驟

1. **有沒有待裁的東西**：讀最後一個 Review 的「只列不擋」與 Resolution。有「只列不裁」或沒人裁過的事 → 不關，拆成新票或整張留 `needs-triage`。
2. **改動已經驗過**：含程式碼的 commit 要在 `verified` 之內——`git merge-base --is-ancestor <改動的 commit> verified`。trunk 紅的期間不關（先處理紅，skill `trunk-red`）。
3. **關**，三條路擇一：
   - **審票棒貼了 `重現：` 行**（一般情況）：`./.protocol/tools/close_reproduced.py <票檔>`。它重跑每一發，全被殺才關，**自己寫 `## 關票` 段並 commit**——之後不要再追加關票段。
   - **快車道（subagent 做、沒有獨立審票棒）**：自己重跑一發突變（skill `reverse-mutation`），票頭改 `needs-close / decider / close`，追加 `## 關票` 段寫明「審的人不是獨立棒」與你重跑的那一發，然後 `./.protocol/tools/close_ticket.sh <票檔>`。
   - **使用者批准、純文件**：同上，關票段寫明是使用者批准、無行為變更所以沒有突變。
4. **提交**：`close_ticket.sh` 不 commit；`git add <票檔> .scratch/QUEUE.md .scratch/QUEUE-archive.md && git commit ...`。前面接檢查時用 `&&`，不要用 `;`。
5. **流程有沒有變**：票的 `Touches:` 含 `CLAUDE.md` 或 `.protocol/docs/agents/` 底下的檔案 → 關完照 skill `skill-upkeep` 維護一次。
6. `close_ticket.sh` 回報 `check_queue.py` 不乾淨時，看是不是**別張票**的問題（例如別的棒還沒併回的 commit）；是的話照實寫進 commit 訊息，不要為了讓它綠而改別張票。
