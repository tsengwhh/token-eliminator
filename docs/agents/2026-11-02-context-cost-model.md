# 一棒的 token 成本從哪裡來（2026-11-02）

這份回答「為什麼燒 token、哪裡能省」。數字都是量來的；量法寫在每一節，要更新就照著重量。

## 成本模型：啟動前綴 × API 呼叫次數

**一個 session 裡每用一次工具就是一次 API 呼叫，而每次呼叫都把目前整段 context 重送一遍。**
所以一棒的輸入總量 ≈ Σ（每次呼叫當下的 context 大小），不是「啟動載入一次」。

- 啟動前綴 = 系統提示 + 工具定義 + skill 清單 + 規則書（CLAUDE.md／AGENTS.md）+ 提示詞，每次呼叫都在。
- 之後讀的檔案、工具輸出、自己的回覆，會疊在前綴後面，一路變大。
- 重送的部分大多命中 prompt cache（claude 讀快取約一成價、寫快取約 1.25 倍；codex 也有快取折扣），
  但**額度與 context 上限照算 token 數**。

量測（`legs.tsv` 最近 60 棒 claude，中位數）：

| 第一次呼叫 context | 最後一次 context | 呼叫次數 | 輸入總量 | 快取寫入 | 前綴 × 次數佔總量 |
|---|---|---|---|---|---|
| 56K | 93K | 20 | 1.44M | 66K | 73% |

codex 棒（`~/.codex/sessions/` 的 rollout，2026-11-02 四棒）：輸入總量 0.69M／1.2M／1.9M／5.3M，
呼叫 14／22／33／73 次，快取命中 94–99%。

量法：`legs.tsv` 的 `prefix_first_turn`、`ctx_last_turn`、`prefix_x_turns`、`num_turns`（由 `.protocol/tools/context_profile.py --summary` 在收棒時寫入）；
codex 看 rollout 裡 `event_msg` / `token_count` 的 `last_token_usage`。

## 推論：能下手的三個地方

1. **前綴變小**——每次呼叫都省，乘上次數。
2. **每棒少呼叫幾次**——工具呼叫一次送多個、票切小。
3. **context 長得慢一點**——工具輸出只看要的部分（`tail`、`grep`），不要整份灌進來。

## 不要做的：讓 session 活著連做好幾張票

直覺是「少開 session 就少載入」，但成本不在開 session，在每次呼叫的重送：

- 前綴照樣每次呼叫都送，一個 token 都沒省。
- 上一張票留下的 context（約 90K）會疊在下一張票的每一次呼叫上——更貴。
- 唯一省到的是開新 session 那一次快取寫入（約 66K），而前後兩棒的前綴相同時，快取有效期間內本來就讀得到。
- 中間 `/clear` 或壓縮會讓快取失效，等於開新 session。

**一棒一個 session、做完就丟，在成本上本來就對。**
例外是很短的回合（例如 `decider_loop` 的裁決回合只做一次查表路由）：啟動佔比遠高於實作棒，
同一輪累積的多個事件合成一個回合才可能划算——先量再決定（`issues/348`）。

**回頭看的條件**：`legs.tsv` 累積 20 列帶 `input_tokens=` 的 `decider-turn`（348 之前約 9 小時 14 列）之後，
算每列 `prefix_first_turn / (input_tokens + cached_input_tokens + cache_write_input_tokens)` 的中位數。
中位數 ≥ 50% 才開「合併事件」的票，未滿就在這裡記下數字、不開票。

## 前綴的組成與已做的瘦身

**claude 棒**：CLAUDE.md 由 35K bytes（`issues/302`）→ 19.6K → 拆出 skill（`issues/318`–`321`）→ 17.9K（派工細節搬進 skill `dispatch`，2026-11-02）。
headless claude 只帶用得到的工具、不帶 MCP（`issues/342`）。

**codex 棒**（codex-cli 0.164.0，同一個「只回覆 ok」提示對照，2026-11-02）：

| 區塊 | 字元 | 備註 |
|---|---|---|
| codex 系統提示 | 21.5K | 砍不掉 |
| skill 清單 | 19.3K（53 個）→ 9.5K（28 個） | `--disable plugins` 拿掉 25 個 plugin skill（`issues/347`） |
| `<multi_agent_role>` | 2.4K | `features.multi_agent=false` **沒有用**，照樣載入 |
| `AGENTS.md` | 0.9K | 只是一行轉向；codex **不展開** `@CLAUDE.md`，棒會自己 `cat` 整份 CLAUDE.md，之後每次呼叫都重送 |
| PUSH 提示詞 | 3.2K | |

第一次呼叫 input：18,197 → 15,689 token（`--disable plugins`）。
剩下的 28 個 skill 來自 `~/.agents/skills`（18）、`~/.codex/skills/.system`（4）、本 repo `.agents/skills`（6），沒有單次執行的關法；
`--enable skip_host_skill_discovery`（under development）試過，120 秒沒有回應。

## CLAUDE.md 還能怎麼瘦

各節大小已經很平均（最大「每天會用到的指令」約 1.8K 字元，其餘 300–600），沒有一整塊能一次搬走。
方向只剩「只有特定角色、特定時刻才用的節搬進 skill」，標題留在 CLAUDE.md 保住 `Rule:` 錨點。量法：

```bash
awk '/^##+ /{if(h)printf "%5d %s\n",n,h; h=$0; n=0} {n+=length($0)+1} END{printf "%5d %s\n",n,h}' CLAUDE.md | sort -rn | head
```
