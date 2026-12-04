#: role: lib
"""Shared message boundaries for decider events."""

MESSAGE_STYLE = (
    '給使用者的訊息（notify.sh）是寫給在手機上看的人：先講結論，用完整、通順的中文句子；'
    '不要逐字翻譯英文，句子裡不夾英文片語（票號、檔名、指令除外）；'
    '不用 verified、棒、trunk 鎖、needs-triage、branch 這類內部詞，改用白話說出它代表的意思；'
    '一則訊息講一件事，超過 5 行就條列；一個回合只在做完時回報一次。'
)

HANDBACK_BOUNDARY = (
    '只做查表的路由（CLAUDE.md 與 .protocol/docs/agents/ 已寫明的規則）。'
    'skill decide〈規則已決定的取捨〉表列的情形不算需要設計或取捨，照表寫 Decision、開票並路由，不停放。'
    '任何需要設計、取捨或使用者決定的事，不要自己裁：'
    '把票改成 Status: ready-for-human / Owner: decider / Stage: parked，'
    '在票尾寫一行為什麼，commit，然後用 ./.protocol/tools/notify.sh 通知使用者。'
    '停放前先自己想出 2 到 4 個可行選項並排序，最優解放第一個、標 A（建議），'
    '每個選項用一句話說它的好處或代價；不可以只丟問題不給建議。'
    '票尾寫一節 ## 待裁（<日期>），逐行列出 A、B、C… 的選項全文。'
    '通知格式：第一行「#<票號> <這張票在做什麼，白話一句> 需要你裁決：<問題一句>」，'
    '接著每個選項一行「A（建議）：…」「B：…」，'
    '最後一行「回覆「<票號> A」即可；要別的做法就寫「<票號> <你的裁示>」。」'
    '票尾停放說明要明示：需要設計或取捨時，啟動互動裁決端 SESSION_ROLE=decider claude；'
    '僅在票尾補授權不會解除本回合的固定查表邊界。'
    '要改主體以外的票，先 ./.protocol/tools/claim_ticket.sh <票>；領不到就不改，寫進自己票的〈只列不擋〉。'
    + MESSAGE_STYLE
)

