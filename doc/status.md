# Janus 目前狀態入口

更新：2026-12-30。本頁只做狀態總覽與導航；詳細交付收據、殘項與下一步集中維護在 [唯一 TODO](todo.md)，避免多處複製造成版本衝突。

## 現役 Dev 上線基準（2026-12-30）

- **Dev `janus-api`（100% 流量）**：`0707842f`（線上 `build-id.txt` 實測 `0707842fe6ea534bf5399ce898894368fa4a104a`、`/health` `ok`、`lease-check #52747544228` PASS；新增持股報表「產業分類」大類占比分頁與後端 `sector_group`，延續 `6ec688e2` 柔和三河流圖與 `dc1f4e3d` 基本資料本益比＋小字基準日；前版可逆回退 `6ec688e2`）。
- **Dev `shioaji-quote-proxy`（`asia-east1`）**：`f32b66ac`（`/fetch` 逐跳重導向白名單驗證＋4 MB 串流上限修補櫃買 `dailyQuotes` 截斷，Run `#52327747051` PASS；實機補齊 `2026-12-28` 全 EOD 鏈 PASS）。
- **Dev 四支盤後 Cloud Run Jobs**：`c7f72d6c`（Run `#52322301909` PASS；補齊 `batch_controller` `import sys` 與 `MarketVolumeAdapter` 非 JSON 退避重試 3 次、修補 `janus-private-pipeline` 重算佇列 `NOTNULLVIOLATION` 並補上 Telegram 失敗告警接線、常態 `pipeline deadline reached` 降級 `WARNING`、多通道 `janus-alert-bot-bundle` 告警與 MoneyDJ ETF 成分股管線；前版可逆回退 `33bb0472`）。
- **盤後批次告警與巡檢**：GCP Cloud Monitoring Email 告警（`tommylin15@gmail.com`，Policy `4403311120149353584`，指標 `janus_batch_job_errors`）＋多通道 `janus-alert-bot-bundle`（Telegram `@tommylin15_bot` 實測 PASS、預留 LINE Messaging API）＋週一～五台灣時間 20:30 排程自動巡檢（`daily-batch-health-check.yml` 實測 `#51940442260` `OK`）。
- **Dev `janus-ceo-analysis`**：**已於 2026-12-26 正式退場**（改由 4 大股市 Skill 隨選 AI 助理承接；歷史 `private.ceo_requests` 表與唯讀查詢端點保留不動）。
- **GCS Object Storage**：2026-12-26 已清理 438 個過期四模型／研究／CEO／舊種子物件（釋放 `304.40 MB`，Run `#51915952898`），並將 `dev-private/pilot-ledger-backups/` 一次性安全收斂至最終穩態 `7 daily + 4 weekly + 4 monthly`（`1,143.80 MB`，Runs `#51919966275`／`#51920271938` PASS）；今日累計釋放 **`3,465.93 MB`（~3.38 GB）**，全 6 桶總容量由 `5.23 GB` 降至 **`~1.85 GB`**（-64.7%）。
- **Dev VM `janus-postgres-dev` 備份與保留腳本**：`9ce05b19`（`/var/lib/janus/tmp` 串流備份、`MAX_OBJECT_BYTES=512 MiB`、`janus-batch-controller` 實機 `CONDITION_SUCCEEDED` PASS）。

## 已完成並上線之核心主線

- [個股介面改版與隨選 AI 助理規格](spec/stock-detail-redesign-and-ai-assistant.md)：停用盤後批次 AI（費用歸零）、個股頁單層 8/5 分頁（預設 `概覽`）、`/overview` 聚合 API 與 5 分鐘快取、7 項安全評估＋近 5 年填息統計、4 大股市 Skill 隨選 AI 助理、觀察股 2 欄深色卡片牆＋雙層清晰信號＋ETF 分頁、深色 `#202024` 持股卡片、15 秒盤中報價更新、ETF `t187ap47_L`＋MoneyDJ `Basic0007B` 成分股權重與快照差異公告（Migration `086`，Live `0050`/`0056` 實測 PASS）。
- [API + AI 個股分析重構規格](spec/ai-stock-analysis-v2.md)（`AI-REF-01`～`06` PASS）：2026-11-23 正式廢除原四個 ML 預測模型，改採確定性計算＋T1–T5 檢核＋AI 結構化防幻覺護欄（Migration `081`；盤後批次預設關閉改採隨選助理）。
- [股利自動推算與一鍵入帳規格](spec/dividend-auto-ledger.md)（`DIV-01`～`04` 全 PASS）：純 `Decimal` 現金／股票股利推算、`private.pending_dividend_events` 與樂觀鎖原子入帳（Migration `080`）、前後月帳本對照與 Owner UAT PASS。
- **盤後排程 22:30 修復與個股圖資 v2（Migration `084`）**：Pipeline A 改排 `22:30` Asia/Taipei 解決信用／當沖 18:30 延遲，並完成公司基本資料／TDCC／法說會／財報比率與 5 年營收上線。
- **已註冊 ETF 官方盤後 EOD OHLCV**、**觀察池非金融 A/B/C 單向鏡像同步**、`janus-batch-controller` 連環失敗修復均已上線 PASS。

## 待觀察與未完成項（詳見 [唯一 TODO](todo.md)）

- `PENDING_NATURAL_TICK`（**2026-12-27 實機回讀 `#52097898168` 皆已自然跑完 PASS**）：`2026-12-26 22:30` 週六維護鏈（`iceberg-compaction`／`stage-cleanup`／`mart-cleanup`／`core-cleanup` 皆 `succeeded`）與 `2026-12-27 00:30` 自然 `ledger-backup`（`112,865,492` B，`backup_retention_succeeded`）皆已正常通過；目前僅剩跨交易日 MoneyDJ ETF 成分股快照差異公告（`announcements.items`）待下一個交易日（`12/28`）盤後自然觸發觀察。
- `NOT_VERIFIED`：真實 Gemini API Key 隨選呼叫之單日 Token 費用收據（受 `TommyGeminiProject` NT$100 hardCap 限制，待 2027/01/01 額度重設）。
- `USER_UAT_PENDING`：個股 ETF 成分股卡片、個人策略報告與隨選 AI 助理之 Owner 真人點擊驗收（CEO 批次已退場）。
- **階段 3（待啟動）**：以同一份 `apps/user_app` 打包 Android 原生 APK。

## 歷史整理索引

- [2026-12-26 文件歸檔清冊](archive/document-cleanup-2026-12-26/README.md)（已廢除四模型與早期階段文件）
- [2026-10-25 文件歸檔清冊](archive/document-cleanup-2026-10-25/README.md)
- [2026-11-01 資安修補結案收據](archive/security-review-2026-11-01.md) ｜ [程式清理結案收據](archive/code-cleanup-2026-11-01.md)

文件提交不等於測試、部署或 runtime 驗收；實際版本以 GitHub `main` 與對應執行收據確認。
