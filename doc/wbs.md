# Janus — 工作責任與順序

更新：2026-12-26。唯一執行狀態、收據與剩餘待辦一律以 [唯一 TODO](todo.md) 與 [狀態入口](status.md) 為準。

## 現行最新主線｜個股介面改版、隨選 AI 助理與系統強化（2026-12-25～2026-12-26）

- **階段 1＋2＋增量一～五（已上線 Dev API `140be967`／Jobs `e2e1d7ce` PASS）**：依 [個股介面改版與隨選 AI 助理 SPEC](spec/stock-detail-redesign-and-ai-assistant.md) 完成盤後批次 AI 預設關閉（`MART_AI_INSIGHT_V2_ENABLED=false`）、單層 8/5 分頁、`/overview` 聚合 API、7 項安全評估＋5 年填息統計、4 大股市 Skill 隨選 AI 助理、觀察股 2 欄深色卡片牆＋雙層信號＋ETF 分頁、持股深色卡片、`t187ap47_L` ETF 管線（Migration `086`）與 15 秒即時報價。
- **階段 3（待啟動）**：以既有 `apps/user_app` 打包 Android 原生 APK。

## 已結案核心主線（CLOSED / PASS）

- **DIV｜股利自動推算與一鍵入帳（`DIV-01`～`04` 全 PASS）**：[SPEC](spec/dividend-auto-ledger.md) ｜ [工程卡](execution-cards/dividend-auto-ledger.md)。Migration `080`、純 `Decimal` 推算引擎、5 支 Additive API、Flutter UI、前後月帳本對照、Owner UAT 與 Jobs Rollout 全數 PASS。
- **AI-REF｜API + AI 個股分析重構（`AI-REF-01`～`06` PASS）**：[SPEC](spec/ai-stock-analysis-v2.md) ｜ [工程卡](execution-cards/ai-stock-analysis-v2.md)。2026-11-23 正式廢除原四個 ML 預測模型，完成確定性計算＋T1–T5 覆核＋防幻覺契約（Migration `081`）；常態盤後批次 AI 已依 2026-12-25 決策改為預設關閉並轉由隨選 AI 助理承接。
- **LIVE-HOME-01｜今日盤中即時線圖與持股摘要（PASS）**：[SPEC](spec/today-live-home-2026-11-04.md)（已於 `140be967` 升級至 15 秒刷新）。
- **ETF-01｜交易標的名冊修復（PASS）**：[SPEC](spec/etf-tradeable-catalog.md)（後續並補齊官方盤後 EOD OHLCV 與 `t187ap47_L` 基本資料）。
- **個人策略與四時段報告（`PS-01`～`04` 已部署 `c909207a`，Owner 實機點擊待驗）**：[SPEC](spec/personal-strategy-briefings.md) ｜ [工程卡](execution-cards/personal-strategy.md)。
- **SEQ-01～08 基礎批次與資料總控（CLOSED）**：[歷史指示](execution-cards/sequential-delivery.md)；原四模型上線與 2027 Q1 模型調校目標已於 2026-11-23 正式廢除。

## 原領域 WBS 索引（參考邊界，不構成額外待辦）

- 資料／總控：[WBS 3](wbs/wbs-3-ingestion-admin.md)
- 私人記帳／快照：[4J](wbs/wbs-4j-personal-workspace.md)、[4R](wbs/wbs-4r-personal-risk.md)
- 智慧計算／Mart：[Specialist](wbs/wbs-5-specialist-engines.md)、[Mart](wbs/wbs-5-intelligence-mart.md)
- API／UI：[WBS 6](wbs/wbs-6-api-and-apps.md)
- 備份／安全／發布：[WBS 7](wbs/wbs-7-security-finops.md)、[WBS 8](wbs/wbs-8-qa-release.md)
- 已結案索引：[完成索引](wbs/completed-index.md) ｜ 暫緩項目：[Parking Lot](parking-lot.md)
