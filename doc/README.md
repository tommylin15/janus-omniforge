# Janus 文件入口

> **最新架構基準（2026-12-26）**：
> - **個股介面改版與隨選 AI 助理（已部署 Dev API `140be967`／Jobs `e2e1d7ce`）**：[正式 SPEC](spec/stock-detail-redesign-and-ai-assistant.md)（盤後批次 AI 預設關閉 `MART_AI_INSIGHT_V2_ENABLED=false`，改採 4 大股市 Skill 隨選 AI 助理、個股單層 8/5 分頁、`/overview` 聚合 API、15 秒盤中即時報價、觀察股深色卡片牆與 ETF `t187ap47_L` 管線 Migration `086`）。
> - **API + AI 個股分析重構（`AI-REF-01`～`06` PASS）**：[正式 SPEC](spec/ai-stock-analysis-v2.md) ｜ [工程卡](execution-cards/ai-stock-analysis-v2.md)（2026-11-23 正式廢除四個 ML 預測模型，保留確定性計算與防幻覺護欄）。
> - **股利自動推算與一鍵入帳（`DIV-01`～`04` 全 PASS）**：[正式 SPEC](spec/dividend-auto-ledger.md) ｜ [工程卡](execution-cards/dividend-auto-ledger.md)（Migration `080`、純 `Decimal` 推算與樂觀鎖原子入帳）。
> - **個人策略與四時段報告（已部署 `c909207a`）**：[正式 SPEC](spec/personal-strategy-briefings.md) ｜ [工程卡](execution-cards/personal-strategy.md)。
> - **排程、備份與資料快照**：[統一批次契約](spec/unified-batch-flow.md)（Pipeline A 盤後 `22:30` Asia/Taipei；VM 串流備份修復 `9ce05b19`）。唯一狀態與待驗收項目請見 [status](status.md) 與 [唯一 TODO](todo.md)。

更新：2026-12-26。本頁只導航，不保存暫停、部署版本或重複待辦。

先讀 [PROJECT_RULES](PROJECT_RULES.md) → [status](status.md) → [唯一 TODO](todo.md)。文件權責與需要使用者決策的重大風險統一見 [專案管理](project-management.md)。

## 1. 先判斷你要回答哪一種問題

| 問題 | 主要來源 | 不應拿來取代 |
|---|---|---|
| 現在程式到底怎麼做 | GitHub `main` 的 code／schema／migration／workflow／tests | Drive 設計稿、歷史文件 |
| 現在在哪裡、下一步是什麼 | `status.md` | 大型 evidence ledger、archive |
| 現在是否真的完成／可用 | tests、CI、deployment、live runtime、trigger／workload／integration evidence；詳見 `todo.md` 與 `spec/operations-and-testing.md` | 「文件已寫完」、舊 checkpoint |
| 完整未完成工作與 acceptance | `todo.md` | archive、舊 roadmap |
| 某 WBS 的責任與驗收邊界 | `wbs.md` → `wbs/*.md` | runtime snapshot |
| 產品／資料／API／治理契約 | `spec.md` → `spec/*.md` | TODO 中的暫時執行筆記 |
| UI 契約 | `ui.md` → `ui/*.md`；User App 最終 presentation 另見 `ui/reference/user-app-final/README.md` | mock screenshot／過期 implementation note |
| 怎麼安全操作 | `runbook-*.md` | 歷史 build ID／revision |
| 已完成／已取代的歷史 | `archive/`（含 `document-cleanup-2026-12-26/` 與 `document-cleanup-2026-10-25/`） | active execution queue |
| 原始設計、研究規劃、決策紀錄 | Google Drive 白名單根目錄 `janusChatGPT` | GitHub／runtime 的實作現況 |

GitHub 與 Drive 不一致時：**目前實作與完成狀態以 GitHub／runtime evidence 為準；原始設計與核准規格可參考 Drive。差異要明確指出，不自行把其中一方覆蓋成另一方。**

## 2. Active 文件地圖

- `PROJECT_RULES.md`：治理、權限、驗證與文件維護規則（§0.6 廢除四模型決策、§0.7 股利自動推算決策）。
- `spec/stock-detail-redesign-and-ai-assistant.md`：**個股介面改版與隨選 AI 助理規格**（現行最新產品主線：停批次 AI、8/5 分頁、`/overview` 聚合、4 大 Skill 隨選助理、觀察股深色卡片牆與 15 秒即時報價）。
- `spec/ai-stock-analysis-v2.md`：**API + AI 個股分析重構規格**（確定性計算、T1–T5 覆核與 5 道防幻覺護欄）。
- `spec/dividend-auto-ledger.md`：**股利自動推算與一鍵入帳規格**（`Decimal` 推算、`private.pending_dividend_events` 與樂觀鎖確認）。
- `spec/personal-strategy-briefings.md`：**個人策略與四時段／週六報告規格**。
- `spec/unified-batch-flow.md`：**統一批次與 `22:30` 盤後排程契約**。
- `spec/data-governance.md`：**統一資料治理入口**（另參 `spec/factor-coverage-retention-ledger.md`、`spec/retention-governance.md`）。
- `spec/shioaji-quote-proxy.md` & `spec/shared-taiwan-egress.md`：**台灣在地報價與代理節點規格**。
- `spec/etf-tradeable-catalog.md`：**ETF 可交易名冊規格**。
- `runbook-dev-deploy.md`、`runbook-batch-controller-dev.md`、`runbook-data-supplement.md`、`runbook-user-oauth-dev.md`：Dev 部署、總控、補資料與 OAuth 維運手冊。
- `archive/document-cleanup-2026-12-26/README.md`：**2026-12-26 歸檔清冊**（已廢除四模型與早期階段文件）。
