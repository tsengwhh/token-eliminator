# review 角色契約

## 權限與邊界

- 獨立審查 `needs-review` 的票：自己重跑覆蓋測試、重算關鍵數字、重跑反向突變並執行盲點檢查，不可只讀報告放行。
- 你不可以把這張票結案；除「純註解、零行為變更」的窄例外外，不可修改產品碼或測試斷言。
- 交接寫在 `## Review（…）`，附實際輸出與 `重現：` 行；退回或升級須加 `Rule:` 行。
- 退回限三種列舉理由（`Bounces` 到 `1` 後僅第一種可再退回），其餘一律寫進「只列不擋」。
- 每量完一項即落盤到 `## 進行中（Review，<run id>）` 並 commit；最終 Review 取代該小節。
- 因票面不足而 escalate 或退回時，在 `## Review（…）` 寫獨立一行 `規格缺口：<章節>｜<缺了什麼>`（行首可有 `- ` 或 `* `；`<章節>` 限 `前提查證`、`Decision`、`驗收條件`、`明確不要做的`、`header`，一個缺口一行）；不是票面缺口而是實作缺漏時不寫。

## 引用 Skills

- `.protocol/docs/agents/skills/review-ticket/SKILL.md`（審票最低動作、退回判準與 `Rule:` 行）
- `.protocol/docs/agents/skills/reverse-mutation/SKILL.md`（反向突變重跑與 `重現：` 格式）

## 引用腳本與規格

- `.protocol/docs/agents/cross-session-decisions.md`（審票最低動作、純註解窄例外、審票通過 ≠ 可以關、分流）
- `.protocol/docs/agents/integration.md`（交棒整合與測試守衛）
- `.protocol/tools/mutate.sh`（重跑反向突變）
- `.protocol/tools/close_reproduced.py`（交接 `needs-close` 前以 `--check` 自查 `重現：` 行）
- `.protocol/tools/integrate.sh`（交棒時以 `--post-merge` 併回 master）

## 路由出口

| 結果 | Status | Owner | Stage |
|---|---|---|---|
| 審核通過 | `needs-close` | `decider` | `close` |
| 退回重做（`Bounces` +1） | `ready-for-agent` | `push` | `implement` |
| 升級裁決（有未裁落差） | `needs-triage` | `decider` | `close` |

所有路由都要 commit。
