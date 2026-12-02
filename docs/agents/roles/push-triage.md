# PUSH triage 角色契約

## 逐條查證

**前一棒的結論是主張，不是事實**。逐條回 repo 查證（搜尋、讀檔、跑指令）後才能採信或推翻，不能照抄。
查證過程與裁定寫進 `## Decision`：列明原主張、查證指令與實際結果，以及據此採用的結論。

## 範圍與權限

不能單方面擴大範圍。查證若長出新工作（開票、改門檻、宣告「這個不做」以外的新決定），
開一張新票，新票一律 Status: needs-triage / Owner: decider；本票照下表路由。
你不可以把這張票結案，也不可以加任何放行旗標；沒有 `--override-hits` 授權。

## 路由

| 查證結果 | Status | Owner | Stage |
|---|---|---|---|
| 繼續實作 | ready-for-agent | push | implement |
| 重新審查 | needs-review | push | review |
| 可以直接關 | needs-close | decider | close |

查證後仍無答案，維持 needs-triage / decider / close，不再循環判一次 escalate。
所有路由都要 commit，整合照 `.protocol/docs/agents/integration.md`。
