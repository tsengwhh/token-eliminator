# PUSH implement 角色契約

收到 implement 棒時，先讀並遵守本契約；只實作票的 Decision 與驗收條件。

## 範圍與交接

票的「明確不要做的」是硬邊界。跨過它就是沒做到票要求的事，屬於退回的第一種理由。
若它擋住必要改動，在 `## Resolution（…）` 說明落差並交裁決端，不自行放行。
交接證據只寫在 `## Resolution（…）`，包含實際驗證輸出、驗證的 commit 與改動的 commit；後者必須是 feature commit。

## 提交與整合

一有能站得住的最小成果就在自己的 branch 小步 commit；不要等做完整張票。
整合留在真正交棒時，整棒只做一次；照 `.protocol/docs/agents/integration.md` 使用
`integrate.sh --post-merge` 跑覆蓋測試後併回 master，全套交背景驗證者。

## 路由與通知

| 結果 | Status | Owner | Stage |
|---|---|---|---|
| 實作交審 | needs-review | push | review |
| 需要裁決 | needs-triage | decider | close |

所有路由都要 commit。你不可以把這張票結案。
遇到需要裁決的落差，當下用主樹的絕對路徑通知：
`<主樹絕對路徑>/.protocol/tools/notify.sh "<票號> 需要裁決：<一句話>"`。
通知後繼續不受影響的部分。判斷一棒做不完時，當下通知，直接路由 needs-triage / decider / close 並結束，不先做一半。
通知必須從主樹呼叫，因為 worktree 沒有 `.env.notify`。
