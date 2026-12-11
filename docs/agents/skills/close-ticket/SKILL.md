---
name: close-ticket
description: 關票——裁決端收到 needs-close 的票時，確認可以關、檢查審票棒貼了重現紅綠輸出（不重跑突變；無 Review 的 L1 票改在隔離樹重跑 Resolution 突變）、用 close_ticket.sh／close_reproduced.py 關並提交。
---

# 關票

**完成的判準：票頭是 `resolved / closed`，票尾有一節 `## 關票` 寫你獨立驗了什麼，QUEUE 三個檔案一致，已 commit。**

規則與理由在 `.protocol/docs/agents/cross-session-decisions.md`〈裁決端關票時要做的三件事〉；做完最後一筆改動的人不自己關票（CLAUDE.md〈收尾〉）。

**`decider_loop` 在跑時（`./.protocol/tools/services.sh status`），互動 session 只把票改成 `needs-close / decider / close` 並 commit，關票交給它**——
由 loop 統一執行關票，避免兩個 session 同時修改同一張票。

## 步驟

1. **有沒有待裁的東西**：讀最後一個 Review 的「只列不擋」與 Resolution。有「只列不裁」或沒人裁過的事 → 不關，拆成新票或整張留 `needs-triage`。
2. **改動已經驗過**：含程式碼的 commit 要在 `verified` 之內——`git merge-base --is-ancestor <改動的 commit> verified`。trunk 紅的期間不關（先處理紅，skill `trunk-red`）。
3. **關**：拆分母票先走下節「母票證據承接」，其餘路徑擇一：
   - **驗證轉綠自動送結案的未開工 `Red:` 票**：路由條件見 [整合規則](../../integration.md)〈master 紅了〉。先獨立核對 trunk 仍綠、`git merge-base --is-ancestor <Red 值> verified` 成功，再逐項讀 Decision／驗收，判斷 culprit 以外是否還有待做事項。有就改回 `ready-for-agent / push / implement`；沒有才寫 `## 關票`，列出核對的 verified SHA、culprit 與各項已無須實作的理由。這類票未實作，不套無 Review 的 L1 突變重跑分支；在 loop 工作樹內維持 `needs-close / decider / close` 並 commit，交排程器落地後在主樹執行 `close_ticket.sh`。無 loop 時才由裁決端直接用 `close_ticket.sh` 關票。
   - **審票棒貼了 `重現：` 行**（一般情況，含票頭 `Mutation: none` 的豁免票）：`./.protocol/tools/close_reproduced.py <票檔>`。它**不重跑突變**：只檢查最後一個 Review 有 `重現：` 行且附「突變被殺：紅 -> 綠」輸出（票頭有 `Mutation: none` 時，改接受最後一個 Review 僅有一行 `重現：不適用 — <理由>` 且不要求突變輸出），通過就關，**自己寫 `## 關票` 段並 commit**——之後不要再追加關票段。
   - **沒有任何 `## Review（…）` 段（L1 直送關票）**：同一條 `close_reproduced.py <票檔>`，改讀最後一個 `## Resolution` 段的 `重現：` 行，且**關票端會自己重跑**——在 master 的臨時 detached 樹逐行執行，任一行非 0 就不關票（exit 1，交給 `close-` 回合）；重跑前先查 `review_policy.review_required`（票頭與估算（`ticket_level.estimate`）皆須為 L1），任一非 L1 或 Touches 命中例外清單（`.protocol/tools/lib/review_policy.py`）就拒絕（「這張票需要審票棒」，exit 1）；`--check`／`--replay-only` 仍只解析不重跑。
   - **快車道（subagent 做、沒有獨立審票棒）**：自己重跑那一發突變（skill `reverse-mutation`，一票一發），票頭改 `needs-close / decider / close`，追加 `## 關票` 段寫明「審的人不是獨立棒」與你重跑的那一發，然後 `./.protocol/tools/close_ticket.sh <票檔>`。
   - **使用者批准、純文件**：同上，關票段寫明是使用者批准、無行為變更所以沒有突變。
   - **逐票關票回合達上限**：loop 已將票停放為 `ready-for-human / decider / parked` 時，先讀票尾 `## 關票回合達上限` 處理失敗原因，再決定後續路由；計數與恢復限制見 [工具手冊](../../tools.md#裁決回合上限與延後通知)。
   - **共用阻塞（exit 6）**：保留 `needs-close / decider / close`，依 [整合規則](../../integration.md#關票共用阻塞) 交給全域熔斷與修復票流程；手動關票也先停止逐票重試，確認同名未結 `Blocker:` 票，缺票才依 [open-ticket](../open-ticket/SKILL.md#關票共用阻塞) 開票。恢復條件是守衛轉綠，修復票本身也須等解凍後關票；本次到此交棒。
4. **提交**：`close_ticket.sh` 不 commit；`git add <票檔> .scratch/QUEUE.md .scratch/QUEUE-archive.md && git commit ...`。前面接檢查時用 `&&`，不要用 `;`。
5. **流程有沒有變**：票的 `Touches:` 含 `CLAUDE.md` 或 `.protocol/docs/agents/` 底下的檔案 → 關完照 skill `skill-upkeep` 維護一次。
6. `close_ticket.sh` 回報 `check_queue.py` 不乾淨時，看是不是**別張票**的問題（例如別的棒還沒併回的 commit）；是的話照實寫進 commit 訊息，不要為了讓它綠而改別張票。


## 關票時發現實作缺漏

關票棒不能寫 `ready-for-agent`（`push_stop_gate.sh` 只放行 `needs-close`／`needs-triage`）。

- 關票棒：路由 `needs-triage / decider / close`，在 `## 關票` 寫 `實作缺漏：…`；屬規格缺口另寫 `規格缺口：<章節>｜…`（計分卡 `spec_gaps` 會計入）。
- 裁決端決定退回實作：`ready-for-agent / push / implement`，`Bounces` 手寫 +1（Bounces +1 之後若 ≥ 2，改 `needs-triage / decider / close`，與審票退回同一上限）。計分卡經 `bounced` 規則自動計入。

## 母票證據承接

**觸發**：子票全結，母票待收斂或最後恢復表已觸發。拆票時的前置資料與恢復表見 [issue-tracker 拆票契約](../../issue-tracker.md#拆票子票標題與母子關聯)。這是既有獨立總驗收的證據承接，不是純文件豁免，也不需再派一棒母票審查。

1. **核對來源（判斷）**：裁決端重讀所有子票的最後 Review、突變與關票紀錄，逐項對照母票全部有效 Decision／驗收，核對 feature commits 的 verified 覆蓋與 trunk 無紅。總驗收必須來自獨立審核；指令在當前整合版本仍對應其宣稱的共同契約。只有子票 resolved、單次綠燈或未核對報告都不足。母票有自身產品 diff 就走原實作／審查流程；總驗收缺項保持停放並具名追蹤，未裁殘留或新設計分歧交 `needs-triage / decider / close`，不進入關票。
2. **建立母票 Review（判斷與記錄）**：前置齊備才在母票追加 `## Review（日期，裁決端母票證據承接）`。寫出逐項核對結論、子票與其最後 Review 的具體位置／commit、驗證與改動的 commits、verified SHA；區分本回合獨立核對與引用的測試數字，明說哪些測試／突變未重跑。具名承接最後總驗收 Review 中全部適用的獨立突變重現指令，精確保留參數；這些指令不代替其他子票的覆蓋。`Rule:` 指向本節。把票路由 `needs-close / decider / close` 並 commit。
3. **檢查證據並關票（機械）**：下列指令均從主樹執行，票檔用相對 repo 路徑。`decider_loop` 在跑時交給既有 close 流程，互動 session 到上一步即交棒；loop 在主樹跑 `--check`（不建隔離樹、不佔車道、不重跑突變），成功才在主樹 close-only。無 loop 才由裁決端依序執行同一流程：

   ```bash
   ./.protocol/tools/close_reproduced.py --preflight <母票檔>
   ./.protocol/tools/close_reproduced.py --check <母票檔>
   ./.protocol/tools/close_reproduced.py --close-only <母票檔>
   ```

   每步 exit 0 才往下；`--check` 只檢查 Review 附的 `重現：` 行與「突變被殺：紅 -> 綠」輸出。關票前確認主樹母票指令與剛檢查的版本相同；有新版本就重新核對。`--close-only` 會再次檢查當前票的證據，並在整合佇列鎖內關票及 commit；它不重跑突變，不能代替步驟 1、2 的來源核對。解析或檢查失敗保留未關狀態、具名追蹤缺項，不以既有綠燈跳過。

### 最後 Review 的解析邊界與示例

現有 [close_reproduced.py](../../../../tools/close_reproduced.py) 的 `evidence_commands(text)`（`review_commands(text)` 為其包裝）要求 `Status: needs-close`，有 `## Review（…）` 段時只讀**最後一個**完整行 `## Review（…）` 到下一個 `## ` 之前的行首 `重現：`（無 Review 段時改讀最後一個 `## Resolution` 段），以 `shlex.split` 解析；指令以 `./.protocol/tools/mutate.sh` 開頭，不經 shell 展開。`--check` 讀的是已提交的 `master:<票檔>`，只證明可解析且附紅綠輸出；`--replay-only --tree` 在指定隔離樹內做同樣的檢查（不跑突變）。另要求該證據段含「突變被殺：紅 -> 綠」輸出；例外是票頭有 `Mutation: none` 且最後一個 `## Review（…）` 僅有一行 `重現：不適用 — <非空理由>`（不可與其他 `重現：` 並存，也不適用於 `## Resolution`），此時不要求 `mutate.sh` 與紅綠輸出。其未裁標題檢查不能取代步驟 1 的語意核對。

以下是格式示例，取自 #749 承接 #753 的三發中的安裝摘要一發；真實交接須填齊步驟 2 的對照與來源，並列出全部適用指令。這個示例未執行突變，不能當作母票驗收或關票紀錄：

```text
Status: needs-close
Owner: decider
Stage: close

## Review（示例，裁決端母票證據承接）

來源：#753 最後獨立 Review 的安裝摘要突變，#749 2026-12-04 母票收斂 Review 已具名引用；本段只示範解析格式。
本回合僅核對來源，未重跑原測試或突變；突變重現由來源的獨立審票棒完成，關票端只檢查承接的指令與紅綠輸出。
Rule: close-ticket〈母票證據承接〉
重現：./.protocol/tools/mutate.sh install.sh 'for role, policy in resolve_role_policies().items():' 'for role, policy in {}.items():' --expect-red test_role_summary_matches_parser_without_writing -- .venv/bin/python -m pytest -q -n 0 tests/test_install_prints_bootstrap_checklist.py -k role_summary_matches_parser_without_writing

<在此貼上來源 Review 中這一發的完整紅綠輸出，包含「突變被殺：紅 -> 綠」；佔位文字不作為證據。>
```
