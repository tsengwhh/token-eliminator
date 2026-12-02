---
name: skill-upkeep
description: 技能與文件維護——一張改了流程的票關掉之後、發現某個程序沒有 skill 可依、或 skill／操作文件寫的步驟與現況對不上時用：判斷每一項程序變化該落在哪（更新 skill、新 skill、CLAUDE.md、.protocol/docs/agents/*.md、腳本、或不落），並直接改好提交。
---

# 技能維護

decider_loop 關掉 `Touches:` 含 `CLAUDE.md`／`.protocol/docs/agents/` 的票後會自動起一個回合叫它。

**完成的判準：觸發這次維護的每一項程序變化都有落點，而且已 commit；commit 訊息逐項列出「變化 → 落點」。**
「不落」也是落點，要寫理由。

**程序變化**＝下一個 session 做某件事的方式變了：新的 exit 碼、新的票頭欄位或合法值、新旗標、新設定鍵、
步驟的順序或判準改了、某一步被工具取代。純內部重構、測試、文案不算。

## 步驟

1. **列出程序變化**：讀觸發的票的 Decision 與 Resolution，以及它 `Touches:` 裡的 `CLAUDE.md`、`.protocol/docs/agents/**`
   在 master 上的現況。沒有觸發的票（自己發現的落差）就從落差本身列。一項一行。
2. **找現有落點**：每一項取一兩個關鍵字（工具名、旗標、header 名、服務名、預設值）
   `grep -rln '<關鍵字>' .protocol/docs/agents/skills CLAUDE.md .protocol/docs/agents/*.md docs/release/README.md`。
   票的 Decision 已經改過某個 skill 或文件 → 那一項只核對：寫的與 master 上的程式行為一致。
3. **分類**，每一項落到下表其中一列：

   | 這一項是 | 落點 |
   |---|---|
   | 每個請求都要知道 | `CLAUDE.md` 一行——要過〈規則書新增內容的入口判準〉（日期、事故、代價），缺一就寫進 `docs/` |
   | 特定情境才用、有一步是判斷 | 涵蓋那個情境的 skill → 更新那一步；沒有 skill 涵蓋 → 過〈新 skill 的門檻〉 |
   | 操作手冊、工具索引、設定表或對外安裝說明的同步變化 | 對應的 `.protocol/docs/agents/*.md`（如 `tools.md`、`protocol-config.md`、`decider-role.md`、`cross-session-decisions.md`、`architecture.md`、`install.md`）；影響消費者使用方式時同步 `docs/release/README.md` |
   | 架構拓樸變動（角色分層、背景服務、狀態機轉移、跨 repo 閉環） | 依 skill `arch-diagram`（`.protocol/docs/agents/skills/arch-diagram/SKILL.md`）同步專案架構文件與對外 README 的 Mermaid 圖 |
   | 每一步都是查表 | 腳本——照 skill `open-ticket` 開票，不寫成 skill |
   | 只有這張票會用到 | 不落，寫理由 |

4. **核對過時**：對這次碰到的每個 skill 與步驟 2 命中的 `.protocol/docs/agents/*.md`（及必要時的 `docs/release/README.md`），把它引用的工具、旗標、exit 碼、預設牆鐘／預算、服務清單與合法 header 值對照 master：
   `rg -o --no-filename '\.protocol/tools/[A-Za-z0-9_./-]+\.(sh|py)' <檔> | sort -u | xargs -r ls`（在 repo 根目錄執行，包含子目錄）；exit 碼、旗標與預設值對照該工具的 `#: usage:` 與原始碼。
   對不上 → **程式是事實，改 skill／文件去配合它**。程式看起來才是錯的 → 照 CLAUDE.md〈不一致要說出來〉開 `needs-triage` 票，文件先不動。
5. **改**：
   - **skill 與 `CLAUDE.md` 只寫「怎麼做」，不寫稽核式紀錄**：不留事件日期、票號出處、事故經過、量測數字當作理由。
     那些屬於票或 `docs/` 的稽核文件；寫在操作文件裡，讀起來和現行規則一模一樣，過期了也沒有人分得出來。
     要說明「為什麼」，就寫成一句原則，不寫成一段故事。〈入口判準〉要的證據寫在 commit 訊息或票裡，不寫進正文。
   - 更新：最小改動，一個意思只留一處；細節指向 `.protocol/docs/agents/tools.md`、`protocol-config.md`，不抄一份。路徑引用照 `.protocol/docs/agents/tools.md`〈文件與工具用法的路徑〉。
   - 新 skill：`.protocol/docs/agents/skills/<name>/SKILL.md`，frontmatter 只有 `name`、`description`。
     description 以情境的那個詞開頭，一個觸發情境寫一次。內文最上面是「完成的判準」，接著編號步驟。
     寫完跑 `./.protocol/tools/link_skills.sh`（建各 agent 目錄的 symlink），把建出來的 symlink 一起提交（`.agents/` 被 gitignore，既有的連結都是 `git add -f` 進來的，照做）。
   - 退役：整個情境已被工具取代、沒有判斷步驟了 → 刪 skill 目錄與各 agent 目錄裡的 symlink，在原本指向它的地方改指向工具。
6. **提交**：`docs(skills): <主題>`，訊息逐項列「變化 → 落點」。一次維護一個 commit；觸發的票已關，不必再改票。

## 新 skill 的門檻

三條都成立才開新 skill，少一條就更新既有 skill 或寫進 `docs/`：

1. **情境可指名**：一句話說得出「什麼時候載入它」，而且那句話跟現有 skill 的 description 不重疊。
2. **至少一步是判斷**（全是查表的是腳本）。
3. **會重複**：之後的票或 session 會再遇到，不是這張票專屬。
