---
name: arch-diagram
description: 架構圖同步——當架構拓樸（角色分層、背景服務、狀態機轉移、跨 repo 閉環）有實質變更，或使用者要求更新／重繪 Mermaid 架構圖時用：對照程式現況更新 architecture.md 與 release README 的 Mermaid 圖並套用高對比規範。
---

# 架構圖同步

**完成的判準：受拓樸變動影響的 Mermaid 圖已與 `master` 程式碼現況一致、符合高對比與語法規範，且相關文件守衛測試全過並已 commit。**

## 步驟

1. **先判斷是否需要動圖**：
   - 只有涉及**拓樸變動**（新增／移除背景服務、角色層級調整、狀態機轉移變更、跨 repo／發佈閉環變更）或使用者明確要求時才改圖。
   - 純參數微調、單一工具旗標增刪或文字勘誤不重畫圖，留在文字表格即可。
2. **從程式碼實查節點，不憑印象畫**：
   - 依變更主題直接核對單一真相來源：
     - 角色與啟動入口：`.protocol/docs/agents/roles/`、`.protocol/.claude/agents/`、`.protocol/tools/push_one.sh`、`.protocol/tools/decider_turn.sh`、`.protocol/tools/remote_chat_turn.sh`
     - 背景服務與派工：`.protocol/tools/services.sh`、`.protocol/tools/push_driver.py`、`.protocol/tools/decider_loop.py`
     - 狀態機與術語：`.protocol/docs/agents/vocabulary.md`
     - 發佈與跨機器回報：`.protocol/tools/report_upstream.sh`、`MANIFEST`
3. **決定更新目標**：
   - 完整內部拓樸、狀態機與角色層級 → 更新該 repo 的架構文件（上游協定 repo 為 `architecture.md`，保留既有 `## ` 標題結構，避免觸發標題數守衛）。
   - 影響消費者理解系統運作方式、背景服務或發佈閉環 → 同步精簡版圖表至對外 README（上游協定 repo 為 `docs/release/README.md`）。
4. **套用 Mermaid 語法與高對比硬規格**：
   - 只使用支援型別：`flowchart TD`/`LR`、`sequenceDiagram`、`stateDiagram-v2`。
   - 含括號、斜線或特殊符號的節點標籤一律用雙引號包住（例：`A["push_one.sh (PUSH 棒)"]`）。
   - **高對比規範（暗色主題可讀）**：任何淺色（pastel）填色的 `style` 一律顯式指定深色文字與邊框寬度，例：
     `style X fill:#e0e7ff,stroke:#4338ca,color:#1f2328,stroke-width:2px`。
   - 控制單圖節點密度：圖只呈現「層級、流向與責任邊界」，細部參數與 CLI 選項留在對應表格。
5. **驗收並提交**：
   - 跑 `.venv/bin/pytest -q tests/test_docs_agents_heading_counts.py tests/test_protocol_mount_paths.py tests/test_repo_relative_markdown_links.py tests/test_cut_release.py` 確認全過。
   - 以明確路徑 `git add` 並提交，commit 訊息寫明更新了哪張圖與對應的拓樸變化。
