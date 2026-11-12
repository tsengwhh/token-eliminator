# 2026-09-11：Portal by Spotify 的「I/O 改道」對照這個 repo

來源：<https://engineering.atspotify.com/2026/9/portal-by-spotify-cut-my-claude-code-token-usage-by-90>。
使用者問「有什麼概念可以加到這個 repo」。這份是回答與量測；票在 `issues/221`。

## 那篇做了什麼

三層：`PreToolUse` hook 擋掉 >350 行的 Read 與 `cat big | …`，改道到兩個跑 Gemini Flash 的
「模式」（bulk-reader 讀檔回結構化答案、code-writer 照 pattern 產測試與設定檔）；bash script 包
CLI；skill 說何時該用。量到 bulk-read 平均省 90% token。作者自己列的限制：不能委派編輯
（行號不可靠）、推理（漏了一個 thread-safety bug）、除錯；每次改道 10–30 秒網路往返。

## 為什麼核心做法在這裡不適用

前提是「agent 的 token 大多花在 I/O」。在這個 repo 的 decider session 量到的不是這樣
（六個 transcript，表在 `issues/221`）：**工具回傳全程 10–35k token，每一個 turn 重讀的前綴
75–148k token。** 帳單是「前綴 × turn 數」。改道 I/O 在這裡沒有 90% 可省，而每次改道 10–30 秒
直接撞〈速度優先於棒數〉。

## 可以借的三個形狀（都不需要第二個模型）

1. **閘門擋下之後給改道路徑。** 已經有：`pipeline_guard.py` 印三種正確寫法；`kill_guard.py`
   的 docstring 明文「Every deny hands back a way through」，DB 拒絕理由裡給了 `cp` 那條路。
   **沒有要補的。**
2. **量「讀」而不是只量「棒」。** 08-30 量的是牆鐘；這次量 context 組成才看見前綴才是大項。
   → `issues/221`：`.protocol/tools/context_profile.py`。
3. **PUSH 棒的冷啟動就是它說的 bulk-read。** 每棒重讀 `CLAUDE.md` 加整張票是 $6 裡最大一條。
   對策不是換模型，是 `subagent_brief.sh` 那種「只給必要段落」的形狀延伸到 PUSH prompt。
   **等 221 的數字出來再裁**——如果前綴裡 `CLAUDE.md` 佔比不高，這一刀不值得。

## 只列不裁

- `record_decider.py` 的 `RATES_USD_PER_MTOK` 沒有 `claude-fable-5-1`，三個 Fable session 記成 `cost=?`，
  `board.py` 的裁決端成本下界漏掉整個 Fable 時期。沒有官方價之前 `?` 是對的；有價再開票。
