# Janus — 唯一 Active TODO

## 2026-12-26｜批次異常與靜默 0 筆多通道告警（方案 B＋方案 C `janus-alert-bot-bundle`＋週一～五 20:30 排程巡檢）上線 PASS（Dev API＋四支 Jobs 統一 `a604b9c3`）

- [x] **方案 C｜多通道 `alert-bot-bundle.v1` 非阻塞告警模組（`3e0c1122` → `a604b9c3`）**：
  - GCP Secret Manager 建立 `janus-alert-bot-bundle`（v2；Telegram `@tommylin15_bot` 已啟用並實測 PASS，結構預留 LINE Messaging API `line.enabled` 擴充欄位），授權 `ingestion-core`、`intelligence-mart`、`private-pipeline`、`janus-ci` 唯讀存取。
  - `packages/alert_notifier.py`：純 stdlib 非阻塞告警模組，支援環境變數或執行期透過 GCE metadata token 按需存取 Secret Manager（不動既有 Cloud Run Jobs 設定 hash）、同時支援 Telegram 與 LINE Messaging API、絕不輸出 Token；內建 `detect_batch_anomalies()` 偵測錯誤狀態與靜默 0 筆資料異常（`rows_upserted=0`、`etf_profiles_loaded=0`、`profiles/ratios/tdcc.upserted=0`），同步輸出 `{"severity":"ERROR","alert_anomaly":true}` 至 `stderr` 供 Cloud Monitoring 捕捉。
  - 已接線至 `jobs/intelligence-mart/intelligence_mart/__main__.py`、`jobs/ingestion-core/ingestion_core/runtime_entrypoint.py`、`jobs/ingestion-core/ingestion_core/batch_controller.py`，並於 `services/api/app.py` 透傳 `etf_profile_v1.holdings.source`；離線單元測試 `tests/test_alert_notifier.py`（4/4 PASS）與 `Janus V2 selective CI` [#51940441538](https://github.com/tommylin15/janus-omniforge/actions/runs/51940441538) PASS。
  - CI 實機 Telegram 驗證（`daily-batch-health-check.yml`, `mode=test-telegram` [#51940174439](https://github.com/tommylin15/janus-omniforge/actions/runs/51940174439) PASS）：`{"sent":["telegram"],"errors":[],"skipped":false}`。
- [x] **方案 B｜GCP Cloud Monitoring Email 告警正式啟用（`scripts/gcp/provision_batch_alerts.py`，Owner Cloud Shell 實機 PASS）**：
  - Email 通知通道：`tommylin15@gmail.com`（`projects/gen-lang-client-0593591102/notificationChannels/17050804836300806610`）。
  - Log-based Metric：`janus_batch_job_errors`（涵蓋 4 支盤後 Cloud Run Jobs 之 `severity>=ERROR` 與 `jsonPayload.alert_anomaly=true`）。
  - Alert Policy：`Janus Dev Batch Jobs Error & Zero-Data Alert`（`projects/gen-lang-client-0593591102/alertPolicies/4403311120149353584`，`COUNT > 0` 立即寄信、`autoClose=3600s`）。
- [x] **週一～五台灣時間 20:30 排程自動巡檢（`.github/workflows/daily-batch-health-check.yml` `workflow_dispatch` ＋ Antigravity 常駐 cron `30 12 * * 1-5` UTC）**：
  - 首次實跑巡檢（`#51940442260` PASS）：4 支 Jobs 近 26 小時零失敗、Dev API `/health` HTTP 200、`0050` 52 檔（`2026-12-24`）正常、`status="OK"`；另確認 `00878` 成分股 31 檔亦已寫入 live Dev。
- [x] **Dev API 100% ＋ 四支盤後 Cloud Run Jobs 統一上版 `a604b9c3059ce823426d9f6b8e103f8744c0b980` PASS**：
  - Full Release [#51940446489](https://github.com/tommylin15/janus-omniforge/actions/runs/51940446489) PASS → 0% Candidate（attempt 110）[#51941398507](https://github.com/tommylin15/janus-omniforge/actions/runs/51941398507) PASS → Auth Boundary（attempt 104）[#51941614590](https://github.com/tommylin15/janus-omniforge/actions/runs/51941614590) PASS → **Dev API 100% Promote（attempt 75）[#51941814560](https://github.com/tommylin15/janus-omniforge/actions/runs/51941814560) PASS**（Live `0050/overview` 已回傳 `"source": "moneydj"`）→ `jobs-baseline` [#51940450975](https://github.com/tommylin15/janus-omniforge/actions/runs/51940450975) PASS → **Dev 4 Jobs Rollout（attempt 93）[#51942018599](https://github.com/tommylin15/janus-omniforge/actions/runs/51942018599) PASS**（回退基準鎖定 `09ef7fbd` 精確 digests）。

## 2026-12-26｜MoneyDJ ETF 成分股權重與確定性快照差異公告上線（Dev API `3e81b18a`＋四支 Jobs `09ef7fbd` 與 `0050`/`0056` Live 實測 PASS）

- [x] **MoneyDJ `Basic0007B` 唯讀實測與純 stdlib 解析＋確定性快照差異引擎（`3e81b18a` → `09ef7fbd`）**：
  - 唯讀探測（`ops-dev-readback-l150-l189-l39.yml`, `mode=probe-moneydj-etf` [#51922093737](https://github.com/tommylin15/janus-omniforge/actions/runs/51922093737) PASS）：確認 `https://www.moneydj.com/ETF/X/Basic/Basic0007B.xdjhtm?etfid={symbol}.TW` 穩定回傳 `HTTP 200` UTF-8 成分股表（`0050` 52 檔、`00878` 31 檔、櫃買債券 ETF `00679B` 40 檔）。
  - `packages/etf_profile.py`：新增純 Python `html.parser` 解析器 `parse_moneydj_etf_holdings()`、`fetch_moneydj_etf_holdings()`（支援 `shioaji-quote-proxy` 與直連備援；誠實標記第三方 `source: "moneydj"`）、確定性快照差異公告 `compute_etf_holdings_diff()`（比對前後日快照自動產出「新增成分股」「剔除成分股」「權重調整 `|Δ| >= 0.5%`」，去重保留近 10 筆）、`merge_etf_profile_with_holdings()`（失敗保留 `last-success`）與 `build_fallback_etf_profile()`（涵蓋櫃買 ETF）。
  - `packages/etf_catalog.py`：將 `www.moneydj.com` 加入 `_PROXY_ALLOWED_HOSTS`（與 `shioaji-quote-proxy` 既有 `ALLOWED_INTEL_HOSTS` 對齊，免重部 Proxy）。
  - `jobs/intelligence-mart/intelligence_mart/stock_detail_pub.py`：修補原 `stock_master` 查詢只抓 `^[1-9]` 普通股而排除 `00` 開頭 ETF 的既有 bug（獨立查詢 `symbol ~ '^00[0-9]{2,4}[A-Z]?$'` 啟用 ETF，嚴守不讀私人持股／自選表邊界）；HTTP 抓取前先結束讀取交易避免 `idle_in_transaction_session_timeout`；依缺值／最舊快照優先輪詢、禮貌節流 `0.25s` 與 `180s` 預算上限；並於回傳摘要記錄 `etf_holdings_refreshed` 與 `etf_profile_error`。
  - `apps/user_app/lib/stock_detail_sections.dart`：於 ETF 持股內容誠實標註 `來源：MoneyDJ（第三方）` 並更新快照比對空狀態提示。
  - 單元測試 `tests/test_etf_profile.py`（6/6 PASS；`3e81b18a` Push CI `Janus V2 selective CI` [#51922443267](https://github.com/tommylin15/janus-omniforge/actions/runs/51922443267) PASS、`Flutter User App` [#51922443251](https://github.com/tommylin15/janus-omniforge/actions/runs/51922443251) PASS；`09ef7fbd` Push CI [#51927481858](https://github.com/tommylin15/janus-omniforge/actions/runs/51927481858) PASS）。
- [x] **Dev 上線與實測驗證 PASS（Dev API `3e81b18a`、四支 Jobs `09ef7fbd`）**：
  - `3e81b18a`（API + UI + 初版 Jobs）：Release [#51922759912](https://github.com/tommylin15/janus-omniforge/actions/runs/51922759912) PASS → 0% Candidate [#51923516716](https://github.com/tommylin15/janus-omniforge/actions/runs/51923516716) PASS → Auth Boundary [#51923733067](https://github.com/tommylin15/janus-omniforge/actions/runs/51923733067) PASS → **Dev API 100% Promote（attempt 74）[#51923949543](https://github.com/tommylin15/janus-omniforge/actions/runs/51923949543) PASS** → Dev 4 Jobs Rollout（attempt 91）[#51924112583](https://github.com/tommylin15/janus-omniforge/actions/runs/51924112583) PASS。
  - `09ef7fbd`（修補 ETF `stock_master` 查詢＋交易提交）：Release [#51927482273](https://github.com/tommylin15/janus-omniforge/actions/runs/51927482273) PASS → 0% Candidate [#51928135819](https://github.com/tommylin15/janus-omniforge/actions/runs/51928135819) PASS → Auth Boundary [#51928399075](https://github.com/tommylin15/janus-omniforge/actions/runs/51928399075) PASS → **Dev 4 Jobs Rollout（attempt 92）[#51928614310](https://github.com/tommylin15/janus-omniforge/actions/runs/51928614310) PASS**。
  - Live API 實測（`https://janus-api-2oo7qbkd5q-uc.a.run.app/api/v1/public/stocks/{symbol}/overview`）：
    - **`0050`**：`data_status="available"`、`holdings.status="available"`、`as_of_date="2026-12-24"`、`total_count=52`（台積電 `60.26%`、聯發科 `6.02%`、鴻海 `3.20%`）。
    - **`0056`**：`data_status="available"`、`holdings.status="available"`、`as_of_date="2026-12-24"`、`total_count=56`（廣達 `6.02%`、南亞科 `4.45%`、南亞 `4.41%`）。
    - 第二輪 `populate-stock-detail-v2`（`#51932123461`）已觸發以補齊剩餘後半段 ETF（如 `00878`、`00919`）；下一次 API 部署將順帶於 `services/api/app.py` 透傳 `holdings.source` 欄位。
- [ ] **下一步（使用者已核准）**：建置批次異常與靜默 0 筆告警（**方案 B：GCP Cloud Monitoring Email 告警至 `tommylin15@gmail.com` ＋ 方案 C：Telegram Bot 非阻塞推播，Secret `janus-alert-telegram` ＋ 週一至週五台灣時間 20:30 排程自動巡檢**）。

## 2026-12-26｜批次瘦身、CEO 批次退場、96 支舊 Workflow／103 筆 `ops/` 歸檔清理、GCS 全 6 桶瘦身（共釋放 3,465.93 MB 至 1.85 GB）與 Dev API＋四支 Jobs 統一上線 `8b66cf14` PASS

- [x] **每晚 22:30 盤後批次瘦身（對現有 User App 功能與資訊 100% 無損）**：
  - `jobs/intelligence-mart/intelligence_mart/market_screening.py` 與 `product_runtime.py`：移除每晚 ~1,900 檔已廢除的 `seq08_quant_rank` 計算與 `MART_RISK_SHADOW_ENABLED` 殘留。
  - `jobs/intelligence-mart/intelligence_mart/analyst_inputs.py`：移除 `pandas`、`research.chatgpt.janus_precision`、`risk_shadow` 與 `valuation_ml_mapping` 四模型 ML 特徵矩陣，改以純 Python 保留 `latest_close`、`financial_input_hash` 與現役 `valuation_reference`（PE/PB 歷史分位）。
  - `jobs/intelligence-mart/intelligence_mart/specialist_runtime.py`：移除 GCS `seq08_native_serving` 指標讀取與 `seq08_quant_rank` 查詢。
- [x] **死碼移除、CEO 批次退場與 Repo 大掃除（淨刪減 35,608 行，`5787ce43` → `43c535e1` → `8b66cf14`）**：
  - 刪除 24 檔零呼叫四模型／ML OOS／CEO／Codex 模組（含 `provider_routing.py`、`codex_worker.py`、`codex_auth.py`、`four_model_serving.py`、`seq08_native_serving.py`、`qlib_double_ensemble/` 等），並自 `jobs/intelligence-mart/Dockerfile` 移除 `node:22`／`@openai/codex` 建置階段；`MART_OPERATION=ceo-request` 改回傳 `{"status":"retired"}`（歷史 `private.ceo_requests` 表與唯讀查詢端點保留不動）。
  - 歸檔 96 支過期一次性 Workflow 至 `.github/workflows/archive/`（現役由 126 支降至 30 支），清除 103 個無引用 `ops/` 檔（由 171 降至 68）。
- [x] **Dev API 100%＋四支盤後 Cloud Run Jobs 統一上版 `8b66cf14bb90cb81d5ae9f87d545f5a992c70d0d` PASS**：
  - CI：`Janus V2 selective CI` [#51914028551](https://github.com/tommylin15/janus-omniforge/actions/runs/51914028551) PASS、`PG Contracts` [#51914028506](https://github.com/tommylin15/janus-omniforge/actions/runs/51914028506) PASS。
  - 發布鏈：Full Release [#51914653193](https://github.com/tommylin15/janus-omniforge/actions/runs/51914653193) PASS → 0% Candidate（`4057307f`, attempt 107）[#51915326272](https://github.com/tommylin15/janus-omniforge/actions/runs/51915326272) PASS → Auth Boundary（`b2d199b5`, attempt 101）[#51915537409](https://github.com/tommylin15/janus-omniforge/actions/runs/51915537409) PASS → **Dev API 100% Promote（`149aec16`, attempt 73）[#51915713104](https://github.com/tommylin15/janus-omniforge/actions/runs/51915713104) PASS**（回退基準 `052e8b64`；線上 `/app/build-id.txt`=`8b66cf14bb90cb81d5ae9f87d545f5a992c70d0d`）→ `jobs-baseline` [#51915723002](https://github.com/tommylin15/janus-omniforge/actions/runs/51915723002) PASS → **Dev 四支 Jobs Rollout（`b48abf2e`, attempt 90, 18m56s, 8 次唯讀 Canary 與排程恢復全過）[#51915941688](https://github.com/tommylin15/janus-omniforge/actions/runs/51915941688) PASS**（回退基準鎖定 `e2e1d7ce` 精確 GHCR digests）。
- [x] **GCS Object Storage 全 6 個 Bucket 掃描與白名單清理 PASS（`#51915734634` → `#51915952898`，共釋放 304.40 MB／438 個過期物件，`dev-private` 4.4 GB 帳本備份與現役 `dev-core` 零異動）**：
  - `dev-research-big-move-500`（`research/`）：刪除 `145` 檔（`285.59 MB`）。
  - `dev-mart`（13 個已廢除四模型／ML OOS／CEO／舊驗收前綴）：刪除 `288` 檔（`3.93 MB`）。
  - `dev-stage`（舊 `seed_data/`）：刪除 `3` 檔（`14.76 MB`）。
  - `cloudbuild-regional`（舊 `source/`）：刪除 `2` 檔（`0.12 MB`）。
  - `dev-core/acceptance/` 6 個 0 MB 舊檔受 Core 不可變保護維持未刪（`errs=6`）。
- [x] **帳本備份保留一次性收斂至最終穩態 `7 daily + 4 weekly + 6 monthly` PASS（`#51919966275` ＋ `#51920271938`）**：
  - 首輪 `#51919966275`（`47/9/4` → `44/8/4`，釋放 `313.71 MB`）→ 一次性 14 輪安全收斂 `#51920271938`（`44/8/4` → **`7/4/4`**，釋放 `2,847.82 MB`，逐輪 `DRY_RUN_PASS` → `APPLY_PASS` 與 generation／bytes 讀回驗證全過）。
  - `pilot-ledger-backups/` 由 `4,305.33 MB` 降至 **`1,143.80 MB`（~1.12 GB）**；今日 6 桶 GCS 累計釋放 **`3,465.93 MB`（~3.38 GB）**，總容量由 `5.23 GB` 縮減 64.7% 至 **`~1.85 GB`**。

## 2026-12-26｜全專案文件歸檔回寫、7 項資安強化修補、程式精簡與前後端操作效能最佳化（Dev API 100% `052e8b64`＋`asia-east1` Shioaji Proxy 上線與 Live HTTP 讀回 PASS）

- [x] **文件全面回寫與舊檔歸檔**：
  - Google Drive `janusChatGPT/` 將 30 項早期 2.0 建議書、舊 WBS／交接卡、已廢除四模型研究資產（`CoLab程式`、`GAS 程式`、`Risk 模型｜研究與重訓`、`模型研究`、`大漲分析`、`janus_step2a_runner`、`資料源` 與早期 `.docx`/`.xlsx` 草稿）全數移入 `歷史文件_2026-12-26/`，同步更新 `00_README_Janus_文件導航.md`、`AGENTS.md` 與 `JANUS_PROJECT_CONTROL.md`。
  - GitHub `doc/` 將 16 份已廢除四模型與早期階段文件 `git mv` 移入 `doc/archive/document-cleanup-2026-12-26/`（附 `README.md` 清冊），新增 `doc/spec/stock-detail-redesign-and-ai-assistant.md`，同步更新 `doc/README.md`、`doc/status.md` 與 `doc/wbs.md`。
- [x] **7 項資安強化與漏洞修補（`052e8b64`，新增回歸測試 `tests/test_security_hardening_20261226.py`）**：
  1. **防跨用戶 AI 助理快取投毒（HIGH）**：`packages/ai_assistant_service.py` 僅在純預設 Skill（`question` 為空）讀寫全域快取，並對 `stock_name`／`industry_name` 消毒及以 `<USER_QUESTION>` 隔離提問邊界。
  2. **防 `shioaji-quote-proxy /fetch` SSRF 重導向與 OOM（HIGH）**：`services/shioaji_quote_proxy/main.py` 停用自動重導向（`follow_redirects=False`），逐跳驗證 HTTPS／443／`ALLOWED_INTEL_HOSTS` 白名單，並改採串流上限 `2,000,000` 位元組讀取；已隨 push 自動部署至 `asia-east1`（[#51895423536](https://github.com/tommylin15/janus-omniforge/actions/runs/51895423536) PASS）。
  3. **修補 7 支 GitHub Actions Workflow 命令注入（MEDIUM）**：`ai-insight-v2-dev.yml`、`etf-ohlcv-backfill-dev.yml`、`corporate-actions-backfill-dev.yml`、`stock-supplement.yml`、`serving-schema-migration-dev.yml`、`ghcr-dev.yml`（含 heredoc 寫入 `GITHUB_OUTPUT`）、`ops-dev-readback-l150-l189-l39.yml` 全數改以 `env:` 雙引號傳參。
  4. **防偽造 `Authorization` 標頭繞過限流（MEDIUM）**：`services/api/app.py` 對 `private`/`admin`/`mcp` 雙重套用 Token 雜湊與 `peer` IP 上限。
  5. **防 MCP OAuth 同意頁點擊劫持（MEDIUM）**：`services/api/mcp_oauth.py` 補齊 `frame-ancestors 'none'` 與 `X-Frame-Options: DENY`。
  6. **強化 MCP OAuth 簽章與 Token 類型隔離（LOW）**：`_unsigned()` 先驗證 `hmac.compare_digest` 再解碼 JSON，並分離 `google` 與 `consent` token kind。
  7. **基線安全標頭與關閉公開 `/openapi.json`（LOW）**：`services/api/app.py` 設 `openapi_url=None` 並於所有回應加入 `X-Content-Type-Options: nosniff` 與 `Referrer-Policy: strict-origin-when-cross-origin`。
- [x] **程式精簡與前後端操作效能最佳化（`052e8b64`）**：
  - 清理 `apps/user_app/lib/final_charts.dart` 中無任何生產或測試引用的死碼 `FvHealthBars`、`FvMonthlyPnlChart`、`_MonthlyPnlPoint`、`_MonthlyPnlPainter`（-218 行）。
  - 後端：`services/api/repository.py` 新增執行緒安全 `LifoQueue` PostgreSQL 連線池（`max_pool_size=8`，消除單一請求 4～7 次新 TLS+PG 連線）與 `to_regclass('control.corporate_actions')` 快取；`services/api/auth.py` 新增 5 分鐘 `resolve_user` TTL 快取（免除每次認證請求寫入 `private.users`）；`services/api/public_runtime.py` 快取 `detail_v2` `to_regclass` 檢查；`services/api/app.py` 新增 `_SelectiveGZipMiddleware`（對 JSON／資產壓縮 >=500B 並繞過 `/api/v1/me/ai-assistant/ask` SSE 串流）、補齊 `canvaskit/` 與字型／WASM 靜態資源 `Cache-Control: public, max-age=86400`、消除 `stock_context` 重複自選查詢；`packages/web_api/core.py` 優化 `price_series` 查詢筆數與 O(N) 前綴和均線計算並將 `datetime.now(Taipei)` 移出迴圈；`packages/stock_safety_and_dividends.py` 改用 `bisect_left` 計算填息。
  - 前端：`apps/user_app/lib/final_stock_detail.dart` 記憶化 `_dailyBars`、`_barsForPeriod` 與 `_dailySummary`（消除 `build()` 內重複解析 300 根 K 線與全量 RSI/KD/MACD 運算），並將 15 秒 `/api/v1/me/portfolio/quotes` 輪詢限縮至 `_isHeld` 標的。
- [x] **CI、Full Release、Dev API 100% 切流與 Live HTTP 讀回全 PASS（來源 SHA `052e8b643f9bbfd8222b9b8b93ab5ae3c68cc41a`，回退基準 `140be967` / `janus-api-00771-tap`）**：
  - Push CI：`Janus V2 selective CI` [#51895423550](https://github.com/tommylin15/janus-omniforge/actions/runs/51895423550)、`Flutter User App` [#51895423690](https://github.com/tommylin15/janus-omniforge/actions/runs/51895423690)、`PG Contracts` [#51895423557](https://github.com/tommylin15/janus-omniforge/actions/runs/51895423557)、`Deploy Shioaji Quote Proxy` [#51895423536](https://github.com/tommylin15/janus-omniforge/actions/runs/51895423536) 全 PASS。
  - 發布鏈：Full Release [#51895761763](https://github.com/tommylin15/janus-omniforge/actions/runs/51895761763) PASS → 0% Candidate（`e6af793c`, attempt 106）[#51896466399](https://github.com/tommylin15/janus-omniforge/actions/runs/51896466399) PASS → Auth Boundary（`030890c7`, attempt 100）[#51896665218](https://github.com/tommylin15/janus-omniforge/actions/runs/51896665218) PASS → **Dev API-only 100% Promote（`c260e811`, attempt 72）[#51896863466](https://github.com/tommylin15/janus-omniforge/actions/runs/51896863466) PASS**（Revision `janus-api-00773-dug`，`ghcr.io/tommylin15/janus-api@sha256:af2f04a68036fc6bb1ed15eef7a576077c0686a5bb27d91504de17f6ce1084aa`）。
  - 獨立 Live HTTP Readback（`https://janus-api-2oo7qbkd5q-uc.a.run.app`）：`/app/build-id.txt`=`200`（`052e8b643f9bbfd8222b9b8b93ab5ae3c68cc41a`）、`/health`=`200`、`/openapi.json`=`404`、匿名 `/api/v1/me/profile`=`401`、`/api/v1/public/stocks/2330/overview`=`200`（`content-encoding: gzip`、`x-content-type-options: nosniff`、`referrer-policy: strict-origin-when-cross-origin`）。

## 2026-12-26｜修復 `janus-batch-controller` 連環失敗（VM 備份 `/tmp` tmpfs 爆滿與保留策略 64 MiB 上限）與實機驗證 PASS

- [x] **根因實證（唯讀診斷 `#51883917783`／`#51884514085` PASS，確認失敗早於 2026-12-25 13:00 Jobs Rollout）**：
  1. **主因（`2026-12-17`～`2026-12-26` 連 10 日 `BACKUP_EXECUTOR_FAILED`）**：`janus-postgres-dev` 的 `/tmp` 為 `484M` `tmpfs`（已用 `164M`、剩 `320M`），而 `scripts/gcp/ledger-durability-dev.sh` 的 `vm_backup()` 在 `/tmp` 同時保留最多 4 份完整備份（`ledger.dump` + `readback.dump` + `period.dump` + `period-readback.dump`）且以 `read()` 整檔讀入記憶體。隨 `janus_control` 成長至 `1.81 GB`（壓縮 dump 由 `87.6 MB` 增至 `112.5 MB`），`daily/*.dump` 上傳 GCS 後即在 `/tmp` `ENOSPC` 失敗；因 `batch_controller.run_chain()` 見 `failed` 拋出 `RuntimeError`，導致當日後續每 2 小時 tick 皆紅燈（`2026-12-25` 假日跳過 EOD、`12-24/22` 全鏈皆 `succeeded`、`stage-cleanup/12-25/22` 亦 `succeeded`）。
  2. **次因（`2026-11-13` 起保留清理 `VALUEERROR`）**：`scripts/gcp/private_ledger_backup_retention.py` 原 `MAX_OBJECT_BYTES = 67_108_864`（64 MiB）、`MAX_OBJECTS = {"daily": 60, "weekly": 16, "monthly": 24}`，導致 `2026-12-13`～`12-16` 備份雖成功但 `retention_status=failed`，且 `daily/` 累積達 `50` 檔（逼近 60 上限）。
- [x] **修復與離線驗證（Commits `ca41661d`／`e5395c35`／`03daaca7`／`ad5d15e1`）**：
  - `scripts/gcp/ledger-durability-dev.sh`：`vm_backup()` 與 `vm_restore_verify()` 暫存目錄改至 `/var/lib/janus/tmp`（`/dev/sda1` 剩餘 > `8 GB`）；上傳改採 `Content-Length` 串流、下載改採 `shutil.copyfileobj(..., 1024*1024)` 並將逾時調為 `300s`；`cmp` 通過後立即刪除 `readback.dump`、每輪 period 結束立即刪除 `period.dump`/`period-readback.dump`。
  - `scripts/gcp/private_ledger_backup_retention.py` 與 `.github/workflows/ledger-backup-controller-dev.yml`：`MAX_OBJECT_BYTES` 調升至 `536_870_912`（512 MiB），`MAX_OBJECTS` 調升至 `{"daily": 120, "weekly": 24, "monthly": 36}`（不改 `POLICY` `7/4/6` 與 `CAP` `3/1/1`）。
  - 補齊 `tests/test_private_ledger_backup_retention.py` 與 `tests/test_controller_ledger_backup.py` 回歸斷言；`Janus V2 selective CI`（含 `seq01-offline`）[#51885399550](https://github.com/tommylin15/janus-omniforge/actions/runs/51885399550) PASS。
- [x] **Full Release → Guarded VM 安裝 → 還原／保留／Controller 實機驗證全 PASS（零 API/Jobs/IAM/Owner 帳本異動）**：
  - Full GHCR Release（`ghcr-dev.yml`, `operation=release`）[#51885645404](https://github.com/tommylin15/janus-omniforge/actions/runs/51885645404) PASS（6m14s）。
  - VM 腳本部署（`ledger-backup-controller-dev.yml`, `phase=install`, `release_run=51885645404`）[#51886317176](https://github.com/tommylin15/janus-omniforge/actions/runs/51886317176) PASS（1m41s；暫停 Scheduler、驗明 Migration 069、安裝新版 `/var/lib/janus/` 腳本並恢復 Scheduler `ENABLED`）。回退基準：`e4209c45` 與舊版 Oct 29 VM 腳本雜湊（`ledger-durability` `3b38b8b3...`、`private_ledger_backup_retention.py` `dd84cb40...`）。
  - 修復與實機驗證（`ops-dev-readback-l150-l189-l39.yml`, `mode=repair-and-verify-ledger-backup`）[#51886552073](https://github.com/tommylin15/janus-omniforge/actions/runs/51886552073) PASS（11m32s）：
    - 安裝雜湊核對一致（`ledger-durability` `e87739cf...`、`private_ledger_backup_retention.py` `1f6872b4...`）。
    - `daily/2026-12-26.dump`（`112,549,790` B、`sha256:a147cb1a...`）隔離還原驗證 **`PASS`**（`owners=4`, `ledger_events=463`, 全部完整性檢查 `true`）；`weekly/2026-12-21.dump`（`95,593,463` B）與 `monthly/2026-12.dump`（`81,024,444` B）`pg_restore --list` 通過。
    - 非異動 dry `pg_dump` 於 `/var/lib/janus/tmp`：`112,550,682` B（`247.21s`、`pg_restore_list_ok=true`），`/tmp` 零增長（`320M` 可用）、`/var` 餘 `8.1G`。
    - 保留清理 `DRY_RUN_PASS` → `APPLY_PASS`：`daily 50→47`（-3）、`weekly 10→9`（-1）、`monthly 4→4`（回收 `341.6 MB`）。
    - 僅對帳 `2026-12-26` 後觸發未覆寫真實 **`janus-batch-controller-m84wm`**：`CONDITION_SUCCEEDED`（`1m7.28s`, `succeededCount=1`, `failedCount=0`, `tick_completed`, `chain_status="settled"`）；讀回確認 `ledger-backup/2026-12-26/00`=`succeeded`/`backup_retention_succeeded`、`2026-12-26`=`succeeded`/`112549790`/`succeeded`。
- [ ] **待自然排程觀察（`PENDING_NATURAL_TICK`）**：
  - `2026-12-26 22:30`（台北時間）週六維護（`iceberg-compaction`）：前次 `2026-12-19/22`（`janus-ingestion-core-q8sb7`）觸發 `iceberg_maintenance.py:506` `weekly_eod_core_catalog_changed` 防線（發生於 12/20 改排 22:30 前）；本週 `12-21`～`12-24` EOD 皆成功且 `12-25` 假日無寫入，未放寬防線，留待自然執行後觀察。
  - `2026-12-27 00:30`（台北時間）自然 `ledger-backup` tick：驗證新版 `/var/lib/janus/tmp` 串流備份與保留清理自動完成（另註：VM `/tmp/tmp.YE6q2YhZai` 為未異動之既有殘留觀察項）。

## 2026-12-24｜AI 洞察 v2 降本方案 B（分級路由＋無顯著變化跳過＋NT$3/日上限）實作、離線測試與 Dev 四支 Jobs Rollout PASS

- [x] **背景與目標**：因應 `TommyGeminiProject`（`gen-lang-client-0593591102`）12 月份 NT$100 `hardCap` 耗盡暫停（實測每日 26–28 檔全量跑 `gemini-4-hydrogen` `LOW` 約 NT$17–20/天），依 Owner 核准執行 **方案 B**，將 `ai-insight-v2` 每日批次成本壓至目標 **≤ NT$3/天**。
- [x] **程式碼變更（`e951f93a`；零 DB Migration、零新增付費 API）**：
  - `packages/ai_insight_engine.py`：新增 `JANUS_LLM_TIERED_ROUTING`（預設 `true`）、標準模型 `JANUS_LLM_STANDARD_MODEL`（預設 `gemini-3.5-flash-lite`）、升級模型 `JANUS_LLM_ESCALATION_MODEL`（預設 `gemini-4-hydrogen`）、無顯著變化跳過 `should_skip_immaterial_update()`（前次為有效 `ai_synthesis`、`OK` 狀態、無新事件、`abs(day_return_pct) < 2.0%` 且 `<= 7` 天內沿用前日摘要確定性轉 `ongoing`）、分級路由 `select_llm_model_for_input()`（`REVIEW`、`WARN` 搭新事件或 `abs(day_return_pct) >= 5.0%` 始升級 Hydrogen）及 `DailyLLMBudget` 硬上限（預設 `max_calls=30`、`max_escalation_calls=3`、`max_tokens=120_000`）。
  - `jobs/intelligence-mart/intelligence_mart/ai_insight_batch.py`：收斂預設環境上限（`MAX_DAILY_LLM_CALLS=30`、`MAX_DAILY_ESCALATION_CALLS=3`、`MAX_DAILY_TOKENS=120000`）、依 `REVIEW → WARN → |單日漲跌幅| desc` 排序確保升級名額優先配給異常個股、預設啟用 `skip_immaterial`（`force_refresh` 或指定 `INSIGHT_V2_SYMBOLS` 時自動關閉）並擴充收據欄位（`immaterial_skip_count`、`standard_llm_calls`、`escalation_llm_calls` 與逐檔 `model_id`）。
  - `.github/workflows/ai-insight-v2-dev.yml`：補齊 `tiered_routing`、`standard_model`、`escalation_model`、`materiality_skip` 四個 `workflow_dispatch` 選填輸入並轉傳環境變數。
  - `tests/test_ai_insight_engine.py`、`tests/test_ai_insight_batch.py`：定向離線單元測試 **24/24 PASS**（含既有 `test_ai_insight_contracts.py`）；Push CI `Janus V2 selective CI` [#51490337650](https://github.com/tommylin15/janus-omniforge/actions/runs/51490337650) PASS。
- [x] **Dev 四支 Jobs Rollout PASS（來源 SHA `e951f93a651916f6471780e5a205dcb86859488e`，回退基準 `c909207a`）**：
  - Full Release [#51490995222](https://github.com/tommylin15/janus-omniforge/actions/runs/51490995222) PASS → Jobs Baseline [#51491913517](https://github.com/tommylin15/janus-omniforge/actions/runs/51491913517) PASS → 0% Candidate（`5fa4f195`, attempt 97）[#51492249945](https://github.com/tommylin15/janus-omniforge/actions/runs/51492249945) PASS → Auth Boundary（`bcbfef1d`, attempt 90，首輪盤中 TAIEX quote 暫態後 `--failed` 重跑）[#51492533097](https://github.com/tommylin15/janus-omniforge/actions/runs/51492533097) PASS → **4 Dev Jobs Rollout（`30b334fa`, attempt 88）[#51493045036](https://github.com/tommylin15/janus-omniforge/actions/runs/51493045036) PASS**（19m18s；8 次唯讀 canary 通過；既有設定 hash 不變；Dev `janus-api` 100% 流量維持 `1782eb1b` 未切換）。
  - GHCR 固定 digests（`e951f93a`）：`janus-intelligence-mart@sha256:47cb8da232d7873d3e7e35562d34dedc271da0d2450ac7ec729fb7df191978fa`、`janus-private-pipeline@sha256:ddbffa1f4f4f15742324ed4ca3153df9edaef811bb7f5fcae269ada112557d8b`、`janus-ingestion-core@sha256:870e12944fc8bf3b914fb45dbc2ac9c0f872120e6b0e761372480ec771b586b2`；回退基準 `c909207a` digests 保留於 `ops/ghcr-jobs-rollout-request.json`。
- [ ] **真實 Gemini API 收據（`NOT_VERIFIED`）**：目前 `TommyGeminiProject` 仍處於 NT$100 `hardCap` 強制暫停狀態，未執行任何呼叫 Gemini API 的實機測試；待 2027/01/01 週期重設或 Owner 確認恢復額度後，再補驗首日實測 Token／費用收據。

## 2026-12-21｜關注清單精簡列表化與個股詳情清爽改版（盤中／長期整併）Dev API-only 100% 切流與實機讀回 PASS

- [x] **正式 Dev API SHA 與可逆回退基準**：現役 Dev `janus-api`（100% 流量）已切換至 **`1782eb1b745859d850441c967931e436ceeb7c7a`**（保留上一版可逆 GHCR 回退基準 **`c909207af8ec73ce8aff4c20c7d98c7ce1eac561`**；本次零 `jobs/` 變更，四支盤後 Jobs 與 `janus-ceo-analysis` 維持 `c909207a` 不異動）。
  - 驗證與發布全鏈收據：後端 Python/PG 合約（`3eaeea73`）[#50774568992](https://github.com/tommylin15/janus-omniforge/actions/runs/50774568992) PASS → Push CI（`1782eb1b`）：`Flutter User App` [#50785296267](https://github.com/tommylin15/janus-omniforge/actions/runs/50785296267) PASS、`Janus V2 selective CI` [#50785296304](https://github.com/tommylin15/janus-omniforge/actions/runs/50785296304) PASS → Full Release [#50789505037](https://github.com/tommylin15/janus-omniforge/actions/runs/50789505037) PASS → 0% Candidate（`cf27e863`, attempt 96）[#50790815801](https://github.com/tommylin15/janus-omniforge/actions/runs/50790815801) PASS → Auth Boundary（`1bc0fb08`, attempt 89）[#50791346575](https://github.com/tommylin15/janus-omniforge/actions/runs/50791346575) PASS → Dev API-only 100% Promote（`7e2edfe8`, attempt 63）[#50791705652](https://github.com/tommylin15/janus-omniforge/actions/runs/50791705652) PASS（`traffic_validation_mode=direct`、`rollback_rehearsal=NOT_REQUESTED`）。
- [x] **交付範圍（零 DB Migration、零新增付費 API、零 Jobs／Scheduler／IAM 變更）**：
  - **關注清單（`FinalWatchlistPage`）**：改為對齊持股頁之精簡 4 欄列表（股票｜現價｜漲跌｜目標價），支援觀察池／已持有篩選 chips 與管理模式（拖曳排序僅於「全部」開放），點選個股進入詳情頁；移除舊版盤中／長期雙分頁與預設圖表抓取。
  - **個股詳情（`FinalStockDetailPage`）**：採淺色白卡清爽版型（Hero、價格／OHLC、狀態膠囊、2×2 技術指標卡、60 日區間進度條、持股條、官方 `control.corporate_actions` 下次／前次除息、法說會倒數與 AI 30 秒速讀預覽），整併為 3 大主分頁（`長期走勢`｜`盤中`｜`基本與 AI`；非普通股顯示 `AI 洞察` 並隱藏公司財報／估值／籌碼），整合互動式 K 線＋MA5/20/60＋MACD(12,26,9)＋KD(9,3,3)、近 5 日反轉信號卡與均線／區間／除息依據卡，並自詳情畫面移除舊版 `FvAttributesCard`、`FvBullBearCard` 與 `ModelTimelinePanel`。
  - **後端 Owner-scoped 唯讀端點**：新增 `GET /api/v1/me/stocks/{symbol}/context`（回傳自選／持股／`can_view_intraday` 與官方下次／前次除息合併資料）與 `GET /api/v1/me/stocks/{symbol}/intraday`（限本人持股或自選標的，否則 404）。
- [x] **獨立 Live HTTP Readback（`https://janus-api-2oo7qbkd5q-uc.a.run.app`）**：`/app/build-id.txt`=`200`（`1782eb1b745859d850441c967931e436ceeb7c7a`）、`/health`=`200`、`/api/v1/public/health`=`200`；匿名 `/api/v1/me/stocks/2330/context`=`401`、`/api/v1/me/stocks/2330/intraday`=`401`、`/api/v1/me/profile`=`401`。
- [x] **Owner 手機實機 UI/UX 驗收 PASS（2026-12-21）**：Owner 已確認手機實機驗收完畢（`https://janus-api-2oo7qbkd5q-uc.a.run.app/app/`）。

## 2026-12-20｜三大 AI 報告功能（個股洞察 v2／個人策略報告／CEO 深度分析）端到端實作、Dev 100% 切流與實機 E2E 驗收 PASS

- [x] **正式上線 SHA 與可逆回退基準**：現役 Dev（`janus-api` 100% 流量、四支盤後 Jobs 與 `janus-ceo-analysis`）已統一對齊 **`c909207af8ec73ce8aff4c20c7d98c7ce1eac561`**（工程演進 `fb844438` → `bfc415a4` → `c909207a`；API 與四支 Jobs 回退保留 `bfc415a4`，`janus-ceo-analysis` 回退保留 `a05f1f4d`）。
  - 前置發布 `bfc415a4`：Release [#50626320405](https://github.com/tommylin15/janus-omniforge/actions/runs/50626320405) → Candidate [#50627183686](https://github.com/tommylin15/janus-omniforge/actions/runs/50627183686) → Auth Boundary [#50627465865](https://github.com/tommylin15/janus-omniforge/actions/runs/50627465865) → Jobs Rollout [#50627717329](https://github.com/tommylin15/janus-omniforge/actions/runs/50627717329) → API 100% [#50629955933](https://github.com/tommylin15/janus-omniforge/actions/runs/50629955933) PASS。
  - 最終發布 **`c909207a`**：Push CI（[#50646059019](https://github.com/tommylin15/janus-omniforge/actions/runs/50646059019)、[#50646059048](https://github.com/tommylin15/janus-omniforge/actions/runs/50646059048)、[#50646059052](https://github.com/tommylin15/janus-omniforge/actions/runs/50646059052)）→ Full Release [#50646076317](https://github.com/tommylin15/janus-omniforge/actions/runs/50646076317)（8/8 PASS）→ Jobs Baseline（`bfc415a4`）[#50646080268](https://github.com/tommylin15/janus-omniforge/actions/runs/50646080268) → 0% Candidate [#50646920443](https://github.com/tommylin15/janus-omniforge/actions/runs/50646920443) → Auth Boundary [#50647210621](https://github.com/tommylin15/janus-omniforge/actions/runs/50647210621) → 4 Dev Jobs Rollout [#50647445379](https://github.com/tommylin15/janus-omniforge/actions/runs/50647445379) → Dev API 100% 切流 [#50649604767](https://github.com/tommylin15/janus-omniforge/actions/runs/50649604767) PASS；實機 HTTP 讀回 `/app/build-id.txt`=`c909207af8ec73ce8aff4c20c7d98c7ce1eac561`、`/health`=`200`、匿名 `/api/v1/me/profile`=`401`。
- [x] **功能一｜個股洞察 v2（`StockInsightV2`，`#50630305160` 實機 PASS）**：
  - 補齊 `janus-intelligence-mart` IAM（`janus-user-api` 具 `roles/run.jobsExecutorWithOverrides`、`roles/run.viewer`，`#50649885818`／`#50650565362` 讀回 `verified=true`），修復 `list_latest_insight_v2` 裸股號對應 `.TW`/`.TWO` 查詢，新增盤後 `22:30` 非阻斷批次接線與手動刷新端點 `POST /api/v1/me/analysis/{symbol}/insight-v2/refresh`（60 秒冷卻）及 Flutter 個股頁「更新 AI 洞察／立即產出 AI 洞察」按鈕與 4 秒輪詢。
  - **27 檔全量批次實測（`janus-intelligence-mart-z772f`，`222.6s`）**：`symbols_processed=27`，**`ai_synthesis_count=25`**、`fallback_count=2`（`2317.TW` 與 `2324.TW` 由防幻覺白名單 `ungrounded_numeric` 攔截並安全降級 `deterministic_fallback`），真實 `gemini-4-hydrogen`（`LOW`）Token 收據：`llm_calls=27`、`prompt_tokens=74,558`、`candidates_tokens=16,713`、`thoughts_tokens=36,715`、**`total_tokens=127,986`**。
  - **單檔強制重算（`janus-intelligence-mart-dk6c8`，`10.3s`）**：`2330.TW` `force_refresh=true` → `ai_synthesis_count=1`、`error_reasons=[]`、`total_tokens=5,841`。
  - **裸股號讀回（`janus-private-pipeline-d5tjb`）**：`2330`、`2317`、`0050` 全數 `found=true`（`insight.v2`、`2026-12-20`）；DB 彙總 `distinct_symbols=28`、`total_rows=33`。
- [x] **功能二｜個人策略與四時段／週六報告（`janus-private-pipeline` → `omniagent-agent-gateway`，實機 PASS）**：
  - 修復無名容器派發（省略 `containerOverrides[].name`）、跳過 Gateway 不支援之 `search=True` 迴圈、將已實證的精簡 6 章報告提示詞導入正式 `services/api/personal_research_worker.py`（`_build_report_prompt(..., concise_schema=True)`）並正規化 `.TW`/`.TWO` 後綴；派發驗證（`janus-private-pipeline-n4xjv`，`#50630305160`）PASS。
  - **兩輪實機 Gateway 驗證（零寫入 Owner 帳本／配額）**：
    - `#50649885818`（`janus-private-pipeline-phbvj`）：`strategy_gen=PASS`（`4.56s`, `1,015` chars）；`production_report_gen=PASS`（`http=200`, `3.44s`, `prompt_bytes=7,721`, `sections=6/6`, **`covered=23/23`**, `missing=[]`, `promptTokens=2,975`, `candidateTokens=662`, `totalTokens=3,637`）。
    - `#50650565362`（`janus-private-pipeline-679bk`）：`strategy_gen=PASS`（`6.67s`, `1,073` chars）；`production_report_gen=PASS`（`http=200`, `3.13s`, `prompt_bytes=7,721`, `sections=6/6`, **`covered=23/23`**, `missing=[]`, `promptTokens=2,975`, `candidateTokens=808`, `totalTokens=3,783`）。
- [x] **功能三｜CEO 深度分析（`janus-ceo-analysis` → `omniagent-agent-gateway`，`2330` 與 `0050` 雙檔實機 PASS）**：
  - 修復 `ceo_worker_deploy.py` 的 benign `client`/`clientVersion`（`568.0.0 → 577.0.0`）漂移誤判，精簡 `_compact_ceo_fact_pack` 與 `_prompt("ceo", ...)`（壓縮真實 `2330` `272 KB → 10,000 B`、`0050` `56.7 KB → 9,214 B`）並支援 Gateway camelCase token 解析與安全驗證標籤（`json_syntax`/`extra_key`/`model_rule`）；`ceo_worker_deploy.py` 成功將 `janus-ceo-analysis` 升級至 **`c909207a`** 並切至標準 Gateway URL `https://omniagent-agent-gateway-2oo7qbkd5q-uc.a.run.app`（`#50649885818`, `exit_code=0`, `rollback_sha=a05f1f4d`）。
  - **首輪驗證 `#50649885818`（`janus-ceo-analysis-gmr6w`）**：`preflight=PASS`、`dispatch_probe`（`janus-ceo-analysis-twllb`, `succeeded=1`, `not_claimed`）；**`2330` PASS**（`PARTIAL`, `stance=neutral`, `has_report=true`, `4.79s`, `5,102` tokens）；`0050` 單次觸發嚴格結構防線攔截（`BLOCKED`, `invalid_fields=["principal_risks"]`, `4,297` tokens）。
  - **重測驗證 `#50650565362`（`janus-ceo-analysis-6td8p`）**：`preflight=PASS`、`dispatch_probe`（`janus-ceo-analysis-655ll`, `succeeded=1`, `not_claimed`）；**`2330` PASS**（`PARTIAL`, `stance=neutral`, `has_report=true`, `5.38s`, `input=4,185 / output=1,098 / total=5,283` tokens）與 **`0050` PASS**（`PARTIAL`, `stance=neutral`, `has_report=true`, `4.07s`, `input=3,567 / output=908 / total=4,475` tokens）。
- [ ] **Owner 真人點擊三按鈕畫面驗收（`USER_UAT_PENDING`）**：為避免代為消耗 Owner 本週個人策略額度、每日報告次數與 CEO 配額，上述 E2E 驗證全程零異動 Owner 私人資料；待 Owner 登入 Dev App 親自實測三個按鈕與報告畫面。另誠實註記：`gemini-3.5-flash-lite` 在 CEO 嚴格 Schema 下仍可能偶發單欄驗證攔截（如 `#50649885818` `0050` 的 `principal_risks`），屆時系統將安全回報失敗且不發布假報告。

## 2026-12-20｜盤後排程改 22:30 修復每日連環失敗（L19）＋個股頁圖資 v2 全 10 項擴充（L337–L347）上線驗收

- [x] **根因實證（Stage 0 `#50578906939`／Stage 0.5 `#50579921496` PASS）**：確認 2026-12-08～12-18 連續 9 個平日 `18:30`（台北時間）失敗皆因 6 支信用／當沖資料集於 `18:30–19:18` 後始公布（當晚僅該 6 支回傳 `rows=0`）；重測 `2026-12-18` 六支全數 100% 取得（`twse-financing` 1321、`twse-sbl` 1323、`twse-dt` 1259、`tpex-financing` 930、`tpex-sbl` 940、`tpex-dt` 855）。另確認 TWSE/TPEx 第 12 款重大訊息含法說會時間／地點；PG 總量 `1.59 GB` 具 61 個月營收保留空間。
- [x] **工程實作與 Dev Migration `084`（`6965af91`／`3fc7f5ea`；`ci-v2` `#50581357075` PASS）**：
  - Pipeline A（`ingestion`、`market-screening`、`private`、`serving-prune`）由 `18:30` 改為 **`22:30` Asia/Taipei**（對齊既有 `30 */2 * * *` Cloud Scheduler，零新增資源；相容 `/22` 與歷史 `/18` 收據）。
  - 套用 Dev PostgreSQL **Migration `084_stock_detail_v2_publications`**（[#50581681694](https://github.com/tommylin15/janus-omniforge/actions/runs/50581681694) PASS）：建立 `control.stock_company_profiles`、`control.stock_detail_publications` 與 `publication.*` `security_barrier` 視圖。
  - 新增確定性運算引擎 `packages/stock_detail_v2.py`、`jobs/ingestion-core/ingestion_core/stock_detail_v2_sync.py`、`jobs/intelligence-mart/intelligence_mart/stock_detail_pub.py`、`GET /api/v1/public/stocks/{symbol}/detail-v2`、`visual-series` 資券／當沖 4 指標、營收保留放寬至 `61` 個月（`1900` 天），及 Flutter 個股頁 MACD(12,26,9)／RSI(6,12)／累計 YoY／近 N 個月新高橫幅與 7 張 v2 資訊卡。
- [x] **初版 `3fc7f5ea` 與兩項線上修正版 `31c71437` 發布與 100% 切流 PASS（保留 `3fc7f5ea` 回退）**：
  - 初版 `3fc7f5ea`：Release [#50581955525](https://github.com/tommylin15/janus-omniforge/actions/runs/50581955525) → Candidate [#50582495864](https://github.com/tommylin15/janus-omniforge/actions/runs/50582495864) → Auth Boundary [#50582694572](https://github.com/tommylin15/janus-omniforge/actions/runs/50582694572) → Jobs Baseline（`70bbb13e`）[#50581684454](https://github.com/tommylin15/janus-omniforge/actions/runs/50581684454) → Jobs Rollout [#50582866582](https://github.com/tommylin15/janus-omniforge/actions/runs/50582866582) PASS；首次 API-only 切流 [#50584538605](https://github.com/tommylin15/janus-omniforge/actions/runs/50584538605) 因遺漏 `skopeo` 失敗（無流量異動），經 `0c62c51b` 改用公開 `ghcr_public_inspect.py` 後 [#50585505227](https://github.com/tommylin15/janus-omniforge/actions/runs/50585505227) PASS（`janus-api-00746-xox`）。首次資料回補 [#50584551291](https://github.com/tommylin15/janus-omniforge/actions/runs/50584551291) 因 `janus-intelligence-mart` `1 GiB` 容器一次載入全表 JSONB 失敗。
  - **修正版 `31c71437a1f4e0b607762093ab291a7487fde568`**（修正 `services/api/public_runtime.py` `market-activity` 連字號對應底線＋改寫 `stock_detail_pub.py` 為純純量串流 `fetchmany(5000)` 與分批多列 upsert＋`tests/test_stock_detail_v2.py`）：`ci-v2` [#50586316647](https://github.com/tommylin15/janus-omniforge/actions/runs/50586316647) PASS → Full Release [#50586530422](https://github.com/tommylin15/janus-omniforge/actions/runs/50586530422) PASS → 0% Candidate（`3870a2b7`）[#50587187132](https://github.com/tommylin15/janus-omniforge/actions/runs/50587187132) PASS → Jobs Baseline（`3fc7f5ea`）[#50587187698](https://github.com/tommylin15/janus-omniforge/actions/runs/50587187698) PASS →（`c2e5f55b` [#50587464076](https://github.com/tommylin15/janus-omniforge/actions/runs/50587464076) 因請求檔 SHA 誤植失敗，無 GCP 異動）→ Auth Boundary（`aefb9df5`）[#50587686455](https://github.com/tommylin15/janus-omniforge/actions/runs/50587686455) PASS → 四支 Jobs Rollout（`536f9e4d`）[#50587844645](https://github.com/tommylin15/janus-omniforge/actions/runs/50587844645) PASS → Dev API 100% 切流（`46f24525`）[#50609619414](https://github.com/tommylin15/janus-omniforge/actions/runs/50609619414) PASS（`janus-api-00748-zid`、`ghcr.io/tommylin15/janus-api@sha256:a35e26b91259f2748fd5056924260740cc49e6e3c52a7c3968734291a213b28b`；API 與四支 Jobs 皆保留 `3fc7f5ea` 精確 digest 可逆回退）。
- [x] **個股頁圖資 v2 實庫資料回補（`#50609619567` PASS）**：
  - `ingestion-core`（`janus-ingestion-core-vw6cj`）：公司基本資料 `2,005` 檔、TDCC 集保籌碼 `2,007` 檔（資料日 `2026-12-18`、解析 `3,003` 檔）、第 12 款法說會累積 `22` 檔（`twse_raw=2`, `tpex_raw=6`, `matched=1`, `errors=[]`）、財報比率 `1,995` 檔（`income=1999`, `balance=1999`, `endpoint_warnings=0`）；重點 5 年營收回填檢查 `13` 檔，`11` 檔已達 `>=48` 個月略過，僅金控 `2882`/`2881` 觸發 FinMind `ValueError`（維持 `29` 個月）。
  - `intelligence-mart`（`janus-intelligence-mart-8qzs4`）：串流版於 `1 GiB` RAM 完成 **`13,549`** 檔運算，寫入 **`40,647`** 筆（`peer_pe_v1`、`attributes_v1`、`bull_bear_v1`）。
- [x] **受控 Pipeline A EOD（`2026-12-18`）與 Post-EOD Live HTTP 讀回 PASS（`#50617248634`）**：
  - 補齊輪 [#50610480850](https://github.com/tommylin15/janus-omniforge/actions/runs/50610480850) 中 `janus-ingestion-core-8tt8s`（`46m14.79s` 補齊 `2026-12-08`～`12-18` 九日資料）與 `janus-intelligence-mart-q5skd`（`14m19.15s`）皆成功，僅控制器達 `3000s` 等待上限安全恢復排程；隨即穩態重跑 **`three-pipeline-acceptance-dev.yml` [#50617248634](https://github.com/tommylin15/janus-omniforge/actions/runs/50617248634) PASS**（`phase=PASS`, `janus-batch-controller-492p4`, `new_resources=0`, `source_sha=31c71437a1f4e0b607762093ab291a7487fde568`）。
  - 獨立 Live HTTP 讀回（`https://janus-api-2oo7qbkd5q-uc.a.run.app`）：`/app/build-id.txt`=`200`（`31c71437a1f4e0b607762093ab291a7487fde568`）、`/health`=`200`、`/api/v1/public/health`=`200`、匿名 `/api/v1/me/profile`=`401`；`2330` 資券當沖四指標全數 `200 available` 且推進至 **`2026-12-18`**（`margin_balance=27964` [10], `margin_short_balance=18000` [9], `sbl_short_balance=12663514` [9], `day_trade_shares=11881000` [10]）；`2330` `detail-v2`（`pe=21.63/19.85, n=170`, `attr=69.3/56.0/22.5`, `bb=+1/6/-2/4`, `tdcc=2026-12-18 major400=86.81%`, `ratio=2026Q3 roe=29.18% debt=29.94%`）、`6488`（`pe=29.79/19.85, n=170`, `attr=87.3/33.1/21.2`, `bb=+1/6/-4/6`, `tdcc=2026-12-18 major400=71.66%`, `ratio=2026Q3 roe=4.92% debt=51.64%`）、`8096`（`status=available`, `pe=5.69/8.86, n=31`, `conf=available 2026-12-22 14:00`）、`1259`（`status=available`, `pe=17.76/12.75, n=34`, `conf=available 2026-12-22 14:30`）；`revenue` 5 年走勢 `2330`／`6488` 皆 `72` 個月（`2020-12-31..2026-11-30`），`2882`／`2881` 為 `29` 個月。

## 2026-12-08｜修復每日 18:30 盤後排程連環失敗與 stock_supplement 卡死（Stage D1/D1.5 根因實證／Proxy 路由＋TPEx 官網端點＋游標防線＋補齊邏輯修復／CI 與 GHCR 四支 Jobs Rollout／受控 Pipeline A EOD 全鏈 PASS；2026-12-20 已改排 22:30，下一次自然排程待觀察）

- [x] **Stage D1 / D1.5 線上唯讀根因定位（`#47834544282`／`#47836477571` PASS）**：於 `99df4324`（`probe-daily-failure`）與 `2ae8702d`（`probe-daily-details`）實測確認自 `2026-10-29` 起共 30 個平日 `ingestion/18` 全數失敗之 7 項根因：(1) `us-central1` 直連 TWSE `MI_MARGN`/`T86`/`TWT93U`/`TWTB4U` 遭 WAF 阻斷（`HTTPError 307` HTML）；(2) `T86?selectType=ALL` 回應約 `1.89MB` 逼近 proxy `2MB` 上限；(3) `tpex-financing`／`tpex-securities-lending-short` 原 OpenAPI 無日期參數且於 18:54–21:50 台北時間仍滯後前日導致 `0/900`，卻在 `__main__.py` 誤設 `successful=True` 推進游標且 `_cursor_is_fresh` 未檢查 `coverage_accepted=False`；(4) `normalise_market_activity` 未略過 `TWTB4U` Table 0 市場總計列（`symbol="None"`）；(5) `stock_supplement` `2891` `revenue` 因歷史 MOPS 列 `fiscal_month=None`/`period_basis=None` 引發 `TypeError: int(None)`；(6) `3491` `ohlcv` 因單日無交易全零停牌列（`2026-07-15`）觸發 `INVALID_PRICE`；(7) `3363`/`2413`/`2344` `valuation` 因虧損期間無 PE（`pb_ratio=ready` 滿 25 個月但 `pe_ratio=partial_history`）未達 `two_year_ready == 2` 而長期回傳 `partial` 強制 `exit(1)`。
- [x] **工程修復與離線單元測試（Commits `064fe6b5`／`70bbb13e`；`ci-v2.yml` `#47968838922` PASS）**：
  - 新增標準函式庫代理客戶端 [packages/taiwan_proxy.py](../packages/taiwan_proxy.py)（嚴格白名單 7 個台灣官方主機、GCP identity token 驗證、強制攔截 `>= 1,999,990` 字元 proxy 截斷並回退直連），並接線至 `jobs/ingestion-core/ingestion_core/{first_batch.py, sources.py, data_supplement.py}` 與 `packages/corporate_actions.py`（支援 UTF-8 BOM 解析與 `307/308/429/5xx` 重試；維持 `403` 不重試契約）。
  - 於 `jobs/ingestion-core/ingestion_core/first_batch.py` 將 `twse-institutional` 改為 `selectType=ALLBUT0999`（實測降至約 `186KB`），將 `tpex-financing` 改為帶日期官網端點 `https://www.tpex.org.tw/www/zh-tw/margin/balance`、`tpex-securities-lending-short` 改為帶日期官網端點 `https://www.tpex.org.tw/www/zh-tw/margin/sbl`（共用 `_normalise_sbl_cells` 解析器），並過濾 `normalise_market_activity` 無股票代號之摘要列。
  - 於 `jobs/ingestion-core/ingestion_core/__main__.py` 新增 `_coverage_is_accepted`，修復 `_cursor_is_fresh`（拒絕目標日 `coverage_accepted=False` 或覆蓋率檢核失敗之已汙染游標）與 `advance_cursor(..., successful=_coverage_is_accepted(item_coverage))`。
  - 於 `jobs/ingestion-core/ingestion_core/{valuation_history.py, stock_supplement.py, supplement_sources.py}` 嚴格過濾 `revenue`/`eps` `period_basis` 與非空期間欄位、`parse_prices` 僅略過全零無交易停牌佔位列（畸形非零 K 棒仍嚴格失敗），並允許已具 2 年 `pb_ratio=ready` 且含 `pe_ratio` 紀錄之虧損股估值視為就緒（不放鬆 `unified_collection.py` 失敗回傳契約）。
  - 新增與更新 `tests/{test_taiwan_proxy.py, test_full_market_sources.py, stage_core_tests/test_stage_core.py, test_stock_supplement.py}` 及唯讀診斷模式 `--mode verify-daily-fix`；`70bbb13e` 通過 `Janus V2 selective CI`（`#47968838922` PASS）。
- [x] **Full Release → 0% Candidate → Auth Boundary → 四支 Jobs Rollout PASS（Dev API 維持 `addc5349` 不切流）**：來源 SHA **`70bbb13e841e755705bf06257ca6d7ca5e5237bc`** 完成 Full Release [#47969288514](https://github.com/tommylin15/janus-omniforge/actions/runs/47969288514) PASS（Python 全套＋Flutter 建置＋四元件 GHCR digest）→ `ops/ghcr-candidate-request.json`（`b2176294`）0% Candidate [#47970288907](https://github.com/tommylin15/janus-omniforge/actions/runs/47970288907) PASS → `ops/ghcr-candidate-boundary-request.json`（`e1b39a7e`）Auth Boundary [#47970544491](https://github.com/tommylin15/janus-omniforge/actions/runs/47970544491) PASS → 先行透過 Jobs Baseline [#47968555895](https://github.com/tommylin15/janus-omniforge/actions/runs/47968555895) 鎖定 `addc5349` 精確 GHCR 摘要回退基準後，於 `f45ba244` 完成四支盤後 Cloud Run Jobs Rollout [#47970784976](https://github.com/tommylin15/janus-omniforge/actions/runs/47970784976) PASS（`janus-ingestion-core` 更新為 `sha256:a7b059d2...`，8 次唯讀 Canary 與排程恢復全過；`janus-api` 100% 流量未更動）。
- [x] **受控 Pipeline A（`eod`, `2026-12-07`）端到端實測＋唯讀 DB/GCS/5 檔股票乾跑驗收 PASS（`#47974908534`／`#47982015290`）**：
  - `three-pipeline-acceptance-dev.yml` Run [#47974908534](https://github.com/tommylin15/janus-omniforge/actions/runs/47974908534)（`release_run=47969288514`、`jobs_run=47970784976`、`group=eod`、`source_date=2026-12-07`）PASS。
  - `ops-dev-readback-l150-l189-l39.yml`（`mode=verify-daily-fix`）Run [#47982015290](https://github.com/tommylin15/janus-omniforge/actions/runs/47982015290) 唯讀讀回確認：
    - `control.batch_occurrences` `controlled/eod/2026-12-07/18` 四階段全數 `succeeded`：`ingestion`（`janus-ingestion-core-wqzdl`）→ `market-screening`（`janus-intelligence-mart-qtq2v`）→ `private`（`janus-private-pipeline-njzk2`）→ `serving-prune`（`janus-ingestion-core-pdw85`）。
    - 最新全市場執行 `494d6de2-ab4c-4615-80a1-7181695a00c4`（`status=succeeded`, `error_code=null`）與 GCS `coverage-inventory.json` 確認 **`coverage_accepted=true`、`coverage_status="complete"`**；先前失敗／缺漏之 6 項融資融券借券當沖資料集全數恢復且通過覆蓋率閘門（`twse-financing` `1068/1098`、`twse-securities-lending-short` `1070/1098`、`twse-market-activity` `1002/1098`、`tpex-financing` `808/900`、`tpex-securities-lending-short` `819/900`、`tpex-market-activity` `742/900`、`twse-institutional` `1071/1098`），全市場游標均已推進至 `2026-12-07`。
    - 於已部署 `janus-ingestion-core` 容器內唯讀乾跑 5 檔先前失敗標的全數 `ok: true`：`2891`（`revenue` `verified_rev_rows=16`, `distinct_months=15`, `expected_months_covered=true`）、`3491`（`ohlcv` `accepted_count=265`, `2025-11-03..2026-12-07`）、`3363`/`2413`/`2344`（`valuation` `pb_ratio=ready` 484 筆／25 個月，`pe_ratio=partial_history`，`ready_under_fix=true`）。
- [ ] **下一個自然平日 `22:30` Asia/Taipei（`14:30` UTC）Cloud Scheduler 自動觸發實機結果觀察（`PENDING_NATURAL_TICK`）**：2026-12-20 已實證 `18:30` 連環失敗根因為 6 支信用／當沖資料集晚於 `18:30–19:18` 公布，並已改排 `22:30`（`31c71437`）且通過 `2026-12-18` 受控 EOD 穩態驗收（`#50617248634` PASS；`2330` 資券當沖四指標皆已推進至 `2026-12-18`）。下一個自然平日 `2026-12-21 22:30`（台北時間）自動排程實執行結果留待該時段過後唯讀確認。

## 2026-11-28｜已註冊 ETF 官方盤後 EOD OHLCV 接入與有限度回補（方案 A：零 DB Migration／盤後共用批次零新增請求／Dev 四支 Jobs Rollout／`2026-11-20`～`2026-11-27` 實庫回補、公開行情 Readback 與 Owner App UI 人工驗收全 PASS）

- [x] **已註冊 ETF 官方盤後 EOD OHLCV 抽取與每日採集接線（Python 3.12 CI PASS）**：在不更動普通股 `MarketVolumeAdapter` 與 `control.market_universe_members` 母體的前提下，於 `jobs/ingestion-core/ingestion_core/sources.py` 新增 `parse_registered_etf_ohlcv`（支援 TWSE `MI_INDEX` 與 TPEx 多表格 `dailyQuotes`），於 `control.py` / `postgres_control.py` 新增 `registered_etf_symbols()` 唯讀查詢（僅選取已啟用且 `instrument_kind IN ('ETF','BOND_ETF')` 之標的），並於 `jobs/ingestion-core/ingestion_core/__main__.py` 重用每日盤後已抓回之同一份官方原始報表同步寫入 `core.ohlcv` 與 `control.stock_serving_recent`（零額外外部請求、零普通股母體污染）；新增離線單元與整合測試 `tests/test_etf_ohlcv_ingestion.py`。
- [x] **有限度 ETF EOD OHLCV 回補管線與手動工作流程**：新增 `jobs/ingestion-core/ingestion_core/etf_ohlcv_backfill.py`（單次上限 31 天、自動跳過週末與休市日、Stage Raw JSON + Core Iceberg + Serving PostgreSQL 同步寫入）、`runtime_entrypoint.py`（`JANUS_DATA_SUPPLEMENT_MODE=etf-ohlcv-backfill`）、`scripts/gcp/backfill_etf_ohlcv_dev.py` 及手動工作流程 `.github/workflows/etf-ohlcv-backfill-dev.yml`（純 `workflow_dispatch`、共用 `janus-dev-runtime-writers` 鎖）。
- [x] **GHCR Full Release → 0% Candidate → Auth Boundary → Jobs Baseline → 四支盤後 Jobs Rollout PASS**：固定來源 SHA **`1d7ca84b1e91f112e1ad7fdac75f440347c8e6e2`** 完成 Full Release [#46113004306](https://github.com/tommylin15/janus-omniforge/actions/runs/46113004306)（Python 3.12 全套 `pytest` + Flutter 建置 PASS 與四映像發布）→ 0% Candidate [#46113419643](https://github.com/tommylin15/janus-omniforge/actions/runs/46113419643) PASS（Dev API 100% 流量維持於 `3e5a1ae6`）→ Auth Boundary [#46113568866](https://github.com/tommylin15/janus-omniforge/actions/runs/46113568866) PASS → Jobs Baseline [#46113647848](https://github.com/tommylin15/janus-omniforge/actions/runs/46113647848) PASS；對齊 `janus-intelligence-mart` 現行設定指紋 `8a0b0873...` 後（前次 preflight [#46113783668](https://github.com/tommylin15/janus-omniforge/actions/runs/46113783668) 無異動安全中止並完成恢復），以 `ca529f76` 完成 Dev 四支盤後 Jobs Rollout [#46114036306](https://github.com/tommylin15/janus-omniforge/actions/runs/46114036306) PASS（`Rollout run completed: PASS`，8 次唯讀 Canary 與排程恢復全過，`d45edd2f` 精確 GHCR 摘要保留 rollback）。
- [x] **Dev `2026-11-20`～`2026-11-27` ETF 官方收盤回補與公開 API Readback PASS**：透過 `.github/workflows/etf-ohlcv-backfill-dev.yml` Run [#46115567641](https://github.com/tommylin15/janus-omniforge/actions/runs/46115567641) 完成回補；獨立唯讀讀回確認 `0050`（92.40 / prev 92.85 / -0.45）、`0056`（46.97 / prev 47.49 / -0.52）、`00878`（29.26 / prev 29.52 / -0.26）、`00919`（28.72 / prev 28.82 / -0.10）於 `GET /api/v1/public/stock-header/{symbol}` 皆恢復 `price_status=available`、`price_source=core_ohlcv`、`quote_state=eod_final`、`trade_date=2026-11-27`、`is_final=true`，且 `visual-series?metric=close&limit=5` 皆回傳 `2026-11-23`～`2026-11-27` 共 5 個官方 `twse` 收盤點（抽檢 `5876`、`2885`、`3711` 亦維持 `eod_final`）。
- [x] **Owner App 持股畫面重新整理人工驗收 PASS**：Owner 於 Janus App 持股／記帳分頁人工確認畫面顯示正常（🕒 與 `待行情` 已清除）。

## 2026-11-28｜股市 `03_候選股與觀察池` 非金融 A/B/C（17 檔）單向鏡像回寫 `private.watchlist`（Release／Dev API 100% 切流／MCP 路由更新／Owner OAuth 授權與實機 mirror 同步及寫後讀回／Owner App UI 人工驗收全 PASS）

- [x] **後端受限寫入 Scope 與鏡像同步端點（本地實作＋單元測試 PASS）**：於 `services/api/mcp_oauth.py` 新增最小權限 `janus.watchlist.write`（預設未指定時仍僅發唯讀 scope，`janus.private.write` 與 `/mcp` 三支唯讀工具維持不變）；於 `services/api/models.py`、`watchlist_sync.py`、`repository.py`、`app.py` 實作 `POST /api/v1/me/watchlist/sync`（支援 `dry_run`、`mirror` 鏡像、`preserve_locked` 鎖定保留、`target_price` 評估價同步、50 檔個人／全域與策略 B 池上限、冪等鍵與樂觀鎖），並於 `tests/test_watchlist_sync.py`、`tests/test_mcp_oauth.py` 通過離線單元測試。
- [x] **本機同步腳本與文件同步**：於 Drive `股市/scripts/sync_watchlist_to_janus.py` 實作嚴格分區解析（僅抓一 A／三 B／四 C，17 檔 + 分析目標價）、PKCE OAuth 授權與 `--dry-run`/`--apply` 同步；已同步 `股市/skills/tw-stock-weekly-scan/SKILL.md`、`doc/PROJECT_RULES.md §1.5` 與 `janusChatGPT/JANUS_PROJECT_CONTROL.md §14`。
- [x] **GHCR Release → 0% Candidate → Auth Boundary → Dev API 100% 切流 → `mcp-oauth`/`mcp-adapter` 路由更新與獨立 Live Readback PASS**：固定來源 SHA **`3e5a1ae69990bed5d8bd7e52cc41119bfffda505`** 完成 Full Release [#46109084892](https://github.com/tommylin15/janus-omniforge/actions/runs/46109084892) PASS → 0% Candidate [#46109884652](https://github.com/tommylin15/janus-omniforge/actions/runs/46109884652) PASS → Auth Boundary & Parity [#46110012068](https://github.com/tommylin15/janus-omniforge/actions/runs/46110012068)（重跑一次後 PASS）→ API-only 100% Promotion [#46110374952](https://github.com/tommylin15/janus-omniforge/actions/runs/46110374952) PASS（前版 `a9f40091` 保留 rollback）→ `ghcr-mcp-route-dev.yml` [#46110482314](https://github.com/tommylin15/janus-omniforge/actions/runs/46110482314) PASS。獨立唯讀讀回確認 canonical API、`mcp-oauth`、`mcp-adapter` 之 `/app/build-id.txt` 皆為 `3e5a1ae69990bed5d8bd7e52cc41119bfffda505`、`/.well-known/oauth-authorization-server` `scopes_supported` 含 `janus.watchlist.write` 且不含 `janus.private.write`、`/health` 回傳 `200`、匿名 `POST /api/v1/me/watchlist/sync` 回傳 `401`。
- [x] **Owner 瀏覽器 OAuth 授權與首次實機 `sync --dry-run` / `--apply` 及寫後收斂讀回 PASS**：Owner 同意核發 `janus.watchlist.write`（`auth-exchange` PASS，`refresh_token_saved: true`）→ `sync`（`--dry-run`）回報 `before_count: 6 -> after_count: 17`、`changed_count: 21`（+15 / ~2 / -4）、`invalid_symbols: []`、`capacity_error: null`、`version_conflict: false` → `sync --apply` PASS（`applied: true`、`sync_id: b356d87c-84bf-4ec3-8678-0eda5853a16b`、`previous_version: 4 -> new_version: 2`、`after_count: 17`）→ 寫後 `--dry-run` 收斂讀回確認 `before_count: 17 -> after_count: 17`、`current_version: 2`、`changed_count: 0`（17 檔全數 `unchanged`）；Owner 於 Janus App 觀察股分頁完成人工畫面驗收 PASS。

## 2026-11-25｜股利自動推算與一鍵入帳（Dev 080 Migration／歷史除權息回補／前後月帳本對照／API 100% 切流／Owner UAT／四支盤後 Jobs Rollout 全 PASS）

- [x] **規格定稿與 GitHub 文件同步（`DOC_ONLY`）**：已將 Drive `06_股利自動推算與一鍵入帳規格書.md`（v1.0）同步至 [SPEC](spec/dividend-auto-ledger.md)、[工程卡](execution-cards/dividend-auto-ledger.md) 與 [PROJECT_RULES §0.7](PROJECT_RULES.md#07-股利自動推算與一鍵入帳規格2026-11-25-最新決策)。
- [x] **DIV-01（Migration 080 Dev 實測 PASS）**：新增 `infra/postgres/migrations/080_dividend_auto_ledger.sql`（含 `control.corporate_actions`、`private.pending_dividend_events` 與 `UNIQUE (user_id, symbol, ex_date, action_type)`）、可逆向降版腳本 `infra/postgres/migrations/rollback/080_dividend_auto_ledger_down.sql`，更新 `analysis_schema_bootstrap.py`、`serving-schema-migration-dev.yml` allow-list 與帳戶刪除清單，並新增 `packages/corporate_actions.py`（TWSE/TPEx 除權息解析器）。Dev PostgreSQL Migration [#45544590751](https://github.com/tommylin15/janus-omniforge/actions/runs/45544590751) PASS。
- [x] **DIV-02（引擎／排程接線＋CI PASS）**：新增純 `Decimal` 確定性推算引擎 `services/api/dividend_engine.py`（重播 $Q_{\text{ex}-1}$、現金＋股票推算、二代健保／ETF／KY／彈性面額邏輯、同日除權息拆分、手動入帳防重複比對與盤後／補掃邏輯、`DIVIDEND_AUTO_SCAN_ENABLED` 開關），並完成盤後公共公司行動同步接線（`jobs/ingestion-core/ingestion_core/corporate_actions_sync.py`、`unified_collection.py`）與私人管線盤後自動掃描接線（`repository.scan_all_owners_dividends`、`services/api/private_pipeline_runtime.py`）；`tests/test_dividend_engine.py`（TC-01～TC-06）與 `tests/test_corporate_actions_sync.py` 通過。
- [x] **DIV-03（5 支 Additive API＋CI PASS）**：於 `services/api/models.py`、`repository.py`、`app.py` 實作 5 支 Additive API 端點（`/me/dividends/pending`、`scan`、`PATCH {draft_id}`、`confirm`、`dismiss`）、補登舊交易自動標記 `STALE`、Single Transaction 原子寫入 `private.ledger_events` 與 `expected_ledger_version` 樂觀鎖；`tests/test_dividend_api.py` 覆蓋 TC-07（`409 Conflict`）與 TC-08（跨 Owner `404` 隔離）通過。
- [x] **DIV-04（Flutter UI＋Widget 測試 PASS）**：新增 `apps/user_app/lib/dividend_pending.dart` 並整合至 `final_ledger.dart`（輕量提示橫幅、分組核對清單、逐筆微調 Bottom Sheet、批次一鍵確認、歷史補掃與 409 衝突提示）；`apps/user_app/test/dividend_pending_test.dart`（含 390px／200% 字級無溢出）通過。
- [x] **Full Release → 0% Candidate → Auth Boundary → API-only 100% 切流與獨立 Live Readback PASS**：初版上線 SHA `37f0539047a234ac0ba02b1095c60e49345341f3`（前版 `44ad2db2f411d9d412a1ed96733a3bf03850fdda` 保留 rollback；[#45544861909](https://github.com/tommylin15/janus-omniforge/actions/runs/45544861909) → [#45545698967](https://github.com/tommylin15/janus-omniforge/actions/runs/45545698967) → [#45545925344](https://github.com/tommylin15/janus-omniforge/actions/runs/45545925344) → [#45546095141](https://github.com/tommylin15/janus-omniforge/actions/runs/45546095141) → [#45546251620](https://github.com/tommylin15/janus-omniforge/actions/runs/45546251620)）；再以 `da8d030c41365453a02960b5090b7140b59042a6`（歷史抓取＋強化防重複對帳，[#45547736972](https://github.com/tommylin15/janus-omniforge/actions/runs/45547736972) → [#45548949381](https://github.com/tommylin15/janus-omniforge/actions/runs/45548949381) → [#45550339238](https://github.com/tommylin15/janus-omniforge/actions/runs/45550339238) → [#45550519592](https://github.com/tommylin15/janus-omniforge/actions/runs/45550519592)）與 `54f4981e75c2366a591728454601e1e83c7a71aa`（修正含 `REVERSAL` 帳本掃描漏選 `reverses_event_id`/`replaces_event_id` 報 `KeyError 503`，[#45558949538](https://github.com/tommylin15/janus-omniforge/actions/runs/45558949538) → [#45559678768](https://github.com/tommylin15/janus-omniforge/actions/runs/45559678768) → [#45559971849](https://github.com/tommylin15/janus-omniforge/actions/runs/45559971849) → [#45560180772](https://github.com/tommylin15/janus-omniforge/actions/runs/45560180772)）升級；最終以來源 SHA **`d45edd2fe0e1190ebcffc46739cdfe99666ba947`**（新增「除權息日前後一個月個人帳本股利對照」`compare_window_label` + `nearby_ledger_dividends` 與單筆「忽略」按鈕）完成 100% 切流：Release [#45561351934](https://github.com/tommylin15/janus-omniforge/actions/runs/45561351934) PASS → 0% Candidate [#45562137582](https://github.com/tommylin15/janus-omniforge/actions/runs/45562137582) PASS → Auth Boundary & Parity [#45562394626](https://github.com/tommylin15/janus-omniforge/actions/runs/45562394626) PASS → API-only 100% Promotion [#45562579540](https://github.com/tommylin15/janus-omniforge/actions/runs/45562579540) PASS；獨立唯讀 HTTP 讀回 `GET /app/build-id.txt` 回傳 `200`（`d45edd2fe0e1190ebcffc46739cdfe99666ba947`）、`GET /health` 回傳 `200`、未登入 `GET /api/v1/me/dividends/pending` 回傳 `401`。
- [x] **歷史除權息（TWSE TWT49U/TWT49UDetail + TPEx exDailyQ）Dev 資料庫一次性回補 PASS**：以 `9b64ae18` 補強 TWSE HiNetCDN `307/308` 防迴圈退避重試與現金增資除權略過，透過 `.github/workflows/corporate-actions-backfill-dev.yml` Run [#45554532978](https://github.com/tommylin15/janus-omniforge/actions/runs/45554532978)（`start_date=2024-01-01`、`include_rights_detail=true`）成功寫入 Dev `control.corporate_actions`，實測抓回 **`7,665`** 筆（現金 `7,195` 筆、股票 `470` 筆，`ex_date` 涵蓋 `2024-01-03`～`2026-12-30`），經 `25` 個壓縮分塊與 `7` 次 Cloud Run Job `janus-ingestion-core` 執行（`ckglf`～`57kpx`）全數 upsert 完成（`status=PASS`）。
- [x] **Owner 真機登入 UAT 與四支盤後 Jobs Rollout PASS**：Owner 本人於 2026-11-25 實機操作 Dev App（`d45edd2f`）確認「歷史掃描 → 前後一個月帳本對照 → 微調／忽略／一鍵入帳」UAT 通過並核准推進；隨即透過 `ghcr-dev.yml` (`jobs-rollout`) Run [#45563829411](https://github.com/tommylin15/janus-omniforge/actions/runs/45563829411) 完成現有四支 Dev Cloud Run Jobs 映像升級至 `d45edd2fe0e1190ebcffc46739cdfe99666ba947`（8 次唯讀 canary `lc7sh`～`h2h5k` 全數 `PASS`、`phase=PASS`、`scheduler_hash` 與既有設定 hash 不變、`44ad2db2` 精確 digest 保留 rollback）。

## 2026-11-23｜廢除四模型：API + 確定性計算 + AI 結構化分析重構（AI-REF-01～06＋Dev Migration 081＋API 100% 切流與 Live Readback PASS；線上真實 LLM Token 成本與盤後 Jobs Rollout 待驗）

- [x] **決策拍板（v1.2）與 GitHub 文件同步（`DOC_ONLY`）**：正式廢除原四個 ML／預測模型（Quant / Risk / Fundamental / Valuation）訓練、推論與 Registry 升版依賴，並將 Drive `05_API與AI分析重構工作包.md`（v1.2）同步至 [SPEC](spec/ai-stock-analysis-v2.md)、[工程卡](execution-cards/ai-stock-analysis-v2.md) 與 [PROJECT_RULES §0.6](PROJECT_RULES.md#06-廢除四模型轉向-api--確定性計算--ai-結構化分析2026-11-23-最新決策)。
- [x] **AI-REF-01（盤點與四模型退場清冊 PASS）**：鎖定基準 SHA `933a077d32a158dd6435f4beef01a1ab71d590c8`，盤點 `packages/analysis_product.py`、`specialists.py`、`change_analysis.py`、`services/api/analysis.py` 與 `apps/user_app/lib/final_*.dart` 引用行號並產出 [ai-ref-01-decommission-inventory.md](spec/ai-ref-01-decommission-inventory.md)。
- [x] **AI-REF-02（三層契約＋Dev Migration 081 實庫 PASS）**：實作 `packages/ai_insight_contracts.py`（`AIAnalysisInput`／`LLMInsightDraft`／`StockInsightV2`、Prompt Injection 標籤跳脫、`llm_input_allowed` 強檢查、`facts_events_hash` 與 `evidence_refs[]` 展開）、`packages/change_analysis.py` Additive v2 相容輸出、`infra/postgres/migrations/081_ai_stock_insight_v2.sql`（含可逆降版腳本及 bootstrap/workflow allow-list）；`tests/test_ai_insight_contracts.py` 與 Dev PostgreSQL Migration [#45572321635](https://github.com/tommylin15/janus-omniforge/actions/runs/45572321635) 全數 PASS。
- [x] **AI-REF-03（T1–T5 確定性覆核引擎＋外部 API Adapter＋四模型停用＋CI PASS）**：實作 `packages/review_rules.py`（T1 股利／T2 金融股與轉虧／T3 無負債與還原價回撤／T4 MOPS 治理與澄清重訊過濾／T5 1–2 月農曆年累計 YoY）、`packages/external_estimates_adapter.py`（`JANUS_EXTERNAL_ESTIMATES_ENABLED`、`llm_input_allowed`、`blocked_basis` 與 `last-success` 保護）並於 `jobs/intelligence-mart/intelligence_mart/specialist_runtime.py` 預設停用 `seq08_native_serving` 四模型推論；`tests/test_ai_ref_03_review_and_adapter.py` 通過。
- [x] **AI-REF-04（Gemini Hydrogen 分析引擎＋5 道防線＋CI PASS）**：實作 `packages/ai_insight_engine.py`（`JANUS_LLM_MODEL`、`AI_SYNTHESIS_ENABLED`、`DailyLLMBudget` 硬上限、`SYSTEM_PROMPT_V2_1_0`、5 道 Post-Validation 防幻覺與禁語防線、快取命中確定性 `new -> ongoing` 轉態與當日最新 `deterministic_fallback`）；`tests/test_ai_insight_engine.py` 全數通過。
- [x] **AI-REF-05（API Additive v2＋Flutter UI 重構＋CI PASS）**：於 `services/api/repository.py`（`list_latest_insight_v2`）與 `services/api/analysis.py` 擴充 `/changes`（`insight_v2`）及 `/today-changes`（`insight_v2_preview`），不呼叫 Page-Load LLM 且完整保留 v1 `observations`；重構 `apps/user_app/lib/final_changes.dart`（30 秒速讀、T1–T5 覆核標籤、可點擊證據標籤與查看更多展開）並移除 `final_analysis.dart` 四模型分數卡；`tests/test_ai_ref_05_api_v2.py`、`test_change_analysis*.py` 與 `apps/user_app/test/insight_v2_card_test.dart`（390px／200% 無溢出）通過。
- [x] **AI-REF-06（10 檔代表樣本驗收矩陣＋Dev API 100% 切流與 Live Readback PASS）**：新增 `tests/test_ai_ref_06_acceptance_matrix.py`（10 檔台股代表樣本：大型／中小型／金融／虧損轉盈／ETF／KY 外幣 USD／處置股／股利持平／澄清重訊＋Injection／國定休市日，與 §6 防幻覺＋Owner 隔離全數通過）並更新 `apps/user_app/test/analysis_product_test.dart`；固定來源 SHA **`a9f40091536ab1991c4d5502ba58a7da55ddeb04`** 完成 Full Release [#45575812631](https://github.com/tommylin15/janus-omniforge/actions/runs/45575812631) PASS（Python＋203 Flutter PASS）→ 0% Candidate [#45576748664](https://github.com/tommylin15/janus-omniforge/actions/runs/45576748664) PASS → Auth Boundary & Parity [#45577116666](https://github.com/tommylin15/janus-omniforge/actions/runs/45577116666) PASS → API-only 100% Promotion [#45577368529](https://github.com/tommylin15/janus-omniforge/actions/runs/45577368529) PASS；Live Readback 確認 `GET /app/build-id.txt` 回傳 `200`（`a9f40091536ab1991c4d5502ba58a7da55ddeb04`）、`GET /health` 回傳 `200`、未登入 `GET /api/v1/me/today-changes` 回傳 `401`（前版 `d45edd2f` 保留 rollback）。
- [x] **第二波外部 API 授權與覆蓋率評估（`PLAN-06` / `AI-REF §7` 評估定案）**：已完成 [external-api-phase2-evaluation.md](spec/external-api-phase2-evaluation.md)。結論：個股線不採用 `FinBridge`、`MarketAux`、`Newsflash`（維持 `blocked_rights` / `not_covered`），`OpenFIGI` 列免付費備援（TWSE/TPEx 共用 `exchCode: "TT"`，本機 VM 直連逾時 `NOT_VERIFIED`）；總經看板推薦 `Currency-api`（實測 `HTTP 200` 含 `TWD`）與 `FRED`（免費 Key 120 req/min），不採用 `Frankfurter`（實測不含 `TWD`）與 `Econdb`（實測 `401`）。
- [x] **後續選配｜Gemini 4 Hydrogen (`LOW`) 實機批次接線、Migration `083` 與真實 Token 實測收據 PASS（2026-12-07）**：已完成 `GeminiInsightCaller`（`packages/ai_insight_engine.py`）、`MART_OPERATION=ai-insight-v2` 批次管線（`jobs/intelligence-mart/intelligence_mart/ai_insight_batch.py`）、Dev PostgreSQL Migration `082_ai_insight_v2_mart_access`（Run [#46217294478](https://github.com/tommylin15/janus-omniforge/actions/runs/46217294478) PASS）及手動流程 `.github/workflows/ai-insight-v2-dev.yml`；先於 SHA `603b7ec1d8695d8ca206d62d0211ed90d6daad4e` 完成降級基線驗證（[#46228668549](https://github.com/tommylin15/janus-omniforge/actions/runs/46228668549)）。2026-12-07 接續完成 **Migration `083_ai_insight_v2_target_symbols_owner`**（Run [#47823465418](https://github.com/tommylin15/janus-omniforge/actions/runs/47823465418) PASS，修正 `control.ai_insight_v2_target_symbols()` 擁有者為 `janus_private_api` 以解決 `janus_mart_publication` 查詢 `private.watchlist` 權限不足）、於程式優先解析既有掛載之 `GEMINI_KEY_BUNDLE`（`gemini-key-bundle:latest`）並預設切換至 **`gemini-4-hydrogen`**＋`thinkingConfig.thinkingLevel=LOW`（移除不相容取樣參數、過濾 `thought` parts、追蹤 `thoughts_tokens`、允許負報酬絕對值白名單與 `deterministic_fallback` 升級重算）；固定來源 SHA **`addc53490e16395e5bdd4e45039632f6bb2ba27c`** 完成 Full Release [#47823919295](https://github.com/tommylin15/janus-omniforge/actions/runs/47823919295) → 0% Candidate [#47824973273](https://github.com/tommylin15/janus-omniforge/actions/runs/47824973273) → Auth Boundary [#47825314810](https://github.com/tommylin15/janus-omniforge/actions/runs/47825314810) → 四支盤後 Jobs Rollout [#47825669598](https://github.com/tommylin15/janus-omniforge/actions/runs/47825669598) PASS（前版 `603b7ec1` 保留 rollback；Dev API 100% 流量未變）。實機觸發 `ai-insight-v2-dev.yml` Run [#47830585554](https://github.com/tommylin15/janus-omniforge/actions/runs/47830585554)（`symbols=""` 走 `control.ai_insight_v2_target_symbols()` 去識別聯集、`llm_model=gemini-4-hydrogen`、`thinking_level=LOW`、`exec=janus-intelligence-mart-wgk9d`、`duration_ms=24013`）PASS：`key_source=gemini_key_bundle`、`gemini_configured=true`、`symbols_processed=3`（`2317.TW` 與 `2882.TW` 為 `ai_synthesis` 通過 5 道防線，`2330.TW` 因上游暫時性 `gemini_http_503:UNAVAILABLE` 安全降級 `deterministic_fallback` 且未中斷批次）、`llm_calls=3`、`prompt_tokens=6685`、`candidates_tokens=1508`、`thoughts_tokens=3414`、`total_tokens=11607`。

## 2026-11-11｜新用戶零資料首次使用｜工程／Dev Live PASS；Owner UAT 已回報完成（2026-12-07）

- [x] **根因及修復**：交易新增時 Flutter Autocomplete 空查詢原本直接回傳空選單，後端 `/api/v1/me/journal/instruments?q=` 亦拒絕空字串；現在可先顯示最多 20 筆有效 TWSE／TPEx 共同股票名冊，再依名稱／代號縮小搜尋，查詢失敗明確顯示，不需先有持股、關注或交易。持股總資產卡增加「設定現金／調整現金」及空持股「新增第一筆交易」入口；現金讀取最新 `cash_version` 後以 Owner/CAS/Idempotency 寫入，首次版本 0 合法，沒有預填假餘額。Flutter 新戶回歸發現並修正現金視窗 `TextEditingController` 過早 dispose 的真實問題。
- [x] **回歸／完整 Release**：Flutter 零現金首次儲存、空持股入口、第一筆股票選取情境與既有全量 analyze／widget／Web build、Python 全量測試 PASS；四元件不可變 GHCR image／匿名 digest 讀回 [#43047426258](https://github.com/tommylin15/janus-omniforge/actions/runs/43047426258) PASS。固定現役 source **`aaef41171804a4f51d80608e282cc04982c0c0de`**。此前 #43030521831／#43030521663 的舊測試契約失敗、#43043579043 真實 Dialog 控制器失效、#43045533033 舊 skopeo 契約失敗、#43046264622 readback Job 漏 checkout 均保留失敗紀錄；完成修正與整套 Release 重驗後始確認 PASS。CI 的 Ubuntu Pillow／skopeo apt DNS 依賴改由已提交品牌資產檢查／公開 OCI digest 驗證，保留來源 SHA 與標籤核對。
- [x] **Dev API-only 100% 與獨立 Live**：0% Candidate [#43048394140](https://github.com/tommylin15/janus-omniforge/actions/runs/43048394140) PASS → OAuth／Owner／Admin／MCP 負向權限與公開行情 parity [#43048751516](https://github.com/tommylin15/janus-omniforge/actions/runs/43048751516) PASS → 既有 Dev API 可逆 100% [#43048993502](https://github.com/tommylin15/janus-omniforge/actions/runs/43048993502) PASS → 獨立唯讀 Live [#43049349108](https://github.com/tommylin15/janus-omniforge/actions/runs/43049349108) `API_LIVE_READBACK_PASS`。現役單一 100% Ready、`/app/build-id.txt` 與固定 source 一致、GHCR digest、公開市場行情及未登入 Owner fence 均有真實收據；前版 `0fab0e9c43fe59a18e1f39cf02112959c7e61ab3` 保留 rollback；不改 Jobs／Scheduler／PG／IAM／Owner 帳本或新增付費資源。
- **新帳號其餘功能盤點（靜態實作與既有測試，非真人 UAT）**：Google OIDC `resolve_user` 首次自動建立 owner-scoped `private.users`；關注股空清單新增，持股／交易／股利預覽與入帳依 Owner 控制；投資風險屬性和券商費率支援 version 0；筆記、個股詳情、個人策略、零持股紀錄／報表需保留真實空態及缺值，不可造假已實現損益。上述其餘首次儲存／顯示 **尚無真正全新 Google 帳號端到端正向收據**。
- [x] **Owner 真人 UAT 已回報完成（2026-12-07）**：使用者於 2026-12-07 明確回覆「1.新用戶零資料首次使用 ,驗收OK」，據此記為 **USER_REPORTED_PASS** 結案。**邊界聲明**：未附獨立新帳號 Google OAuth 寫入／讀回機器收據或畫面截圖，該等細部機器證據仍為 `UNKNOWN`，不將口頭驗收延伸為自動化機器讀回證明。

## 2026-11-11｜已實現損益「待更新」與紀錄頁延遲（工程／Dev 100%／獨立 Live PASS；Owner 本人驗收完成）

- [x] **根因及工程**：月／個股摘要舊端點依賴 Private Mart 快照；若 `ledger_version` 比最新交易事件落後就清空 `items`，前端誤把每個空摘要當「已實現損益 待更新」。紀錄頁同時發起歷史、月份、個股、年度四個 owner API，且 9 秒逾時靜默變成空資料。修正改由既有 `calculate_marts` 移動平均成本、費稅、現金股利、沖銷更正規則直接自 Owner ledger 版本化衍生 annual/monthly/symbol，單一 owner `/journal/records?year=` API 載入全部；逾時/409 不假裝已完成。
- [x] **CI**：Python API 與回歸 [#42968596267](https://github.com/tommylin15/janus-omniforge/actions/runs/42968596267) PASS，Flutter 全量與 Web build [#42968488308](https://github.com/tommylin15/janus-omniforge/actions/runs/42968488308) PASS；舊 mock 契約與 JSON Decimal 型別造成的第一輪失敗已修復，舊記錄保留。
- [x] **固定 Release／Dev 100%／Live PASS（兩輪）**：第一輪核心修復 full [#42968898297](https://github.com/tommylin15/janus-omniforge/actions/runs/42968898297) → 0% [#42969885414](https://github.com/tommylin15/janus-omniforge/actions/runs/42969885414) → Auth + public行情 [#42970039084](https://github.com/tommylin15/janus-omniforge/actions/runs/42970039084) → API-only 100% [#42970187286](https://github.com/tommylin15/janus-omniforge/actions/runs/42970187286) → 獨立 Live [#42970356061](https://github.com/tommylin15/janus-omniforge/actions/runs/42970356061) 全 PASS；source `965d50ec8d1139e87ab242638063e69dd8459dc9`。第二輪移除持股首屏多餘的交易歷史 GET，Flutter full／Web [#42970622783](https://github.com/tommylin15/janus-omniforge/actions/runs/42970622783) PASS，fixed GHCR [#42970929789](https://github.com/tommylin15/janus-omniforge/actions/runs/42970929789) → 0% [#42971563776](https://github.com/tommylin15/janus-omniforge/actions/runs/42971563776) → Auth＋行情 parity [#42971772461](https://github.com/tommylin15/janus-omniforge/actions/runs/42971772461) → API-only 100% [#42971889927](https://github.com/tommylin15/janus-omniforge/actions/runs/42971889927) → 獨立 Live [#42972065939](https://github.com/tommylin15/janus-omniforge/actions/runs/42972065939) 全 PASS。**現役 source `0fab0e9c43fe59a18e1f39cf02112959c7e61ab3`**，舊 `965d50ec...` 保留 rollback；未更動 Jobs／Scheduler／PG／IAM／Owner 資料或增加付費資源。首次 0% [#42969568268](https://github.com/tommylin15/janus-omniforge/actions/runs/42969568268) 因 GitHub Lease 釋放後讀回失敗 FAIL，不能代替成功收據；用新 run 安全重驗通過。

- [x] **Owner 本人操作驗收（2026-11-11 使用者回報 PASS）**：先前請使用者於 [Dev App](https://janus-api-2oo7qbkd5q-uc.a.run.app/app/) 檢查「持股／記帳 → 紀錄」之月份／個股／年度已實現損益與頁面反應；使用者本輪明確回覆「驗收完畢」，據此將這次的手機 Owner UAT 記為 **USER_REPORTED_PASS**，本工作線正式結案。工程、CI、100% Dev 切流和獨立 Live 驗收收據分別保留。**並未取得各月份計算明細的獨立對帳、逐筆 Owner API 收據或手機載入秒數**，這些數據證據仍 UNKNOWN，不由「驗收完畢」推定具體數字或效能指標。

## 2026-11-11｜今日／關注分鐘圖修復（Dev／公開 Live PASS；Owner 手機 UAT 已回報完成）

- [x] **圖表＋行情修正**：3231 缺前收可顯示真實價格線但不假造 0%；5876 不連虛構分鐘，保留回補結果與重查缺口。API 避免公開首屏 Iceberg 冷查、同步 broker 等待、同日重複 EOD 讀取；Shioaji Proxy 過期 callback 不再冒充新報價。Proxy test+deploy [#42945494536](https://github.com/tommylin15/janus-omniforge/actions/runs/42945494536) PASS，simulation-only 未改。
- [x] **Full Release → Dev 100%**：固定 GHCR [#42943952618](https://github.com/tommylin15/janus-omniforge/actions/runs/42943952618) PASS（source `775fdc5343a46d26e1922063c59bc60ed283fe03`），0% [#42944621819](https://github.com/tommylin15/janus-omniforge/actions/runs/42944621819) PASS，Auth／盤中 parity [#42944864987](https://github.com/tommylin15/janus-omniforge/actions/runs/42944864987) attempt3 PASS，可逆 API-only 100% [#42946507915](https://github.com/tommylin15/janus-omniforge/actions/runs/42946507915) PASS。前一來源 `ac9e0309` 保留 rollback，不改其他 Jobs／Scheduler／資料／IAM。
- [x] **獨立正式 Live**：[三檔公開行情 #42946245806](https://github.com/tommylin15/janus-omniforge/actions/runs/42946245806) 與 [100% 現役 #42946704452](https://github.com/tommylin15/janus-omniforge/actions/runs/42946704452) PASS；3231、5876 同日 `intraday`／HTTP200、有前收；大盤 EOD 30 期、融資 10 期、法人 3 類；build ID/immutable digest、匿名 Owner fence PASS。
- [x] **2026-11-11 Owner 手機 UAT（使用者回報）**：使用者在前輪要求於 Dev App 檢查「今日 3231」與「關注 5876」後回覆「完成」，據此記錄兩張圖的本人操作驗收完成；既有 CI／100% API 發布／公開行情 Live 證據獨立保存。**沒有單獨的每分鐘 PG Kbar row count、回補前後筆數、全 270 分鐘覆蓋率或兩輪刷新逐筆紀錄**，仍為 UNKNOWN，不將主觀 UAT 擴大成全面資料涵蓋證明。


## 2026-11-10｜今日盤中分鐘缺口與長期大盤摘要（工程／Dev 100%／獨立 Live PASS；Owner UAT 已回報完成（2026-12-07））

- [x] **CODE／UI**：Kbar 回補資格改為真實分鐘時間槽，檢查盤初／內部／末段缺口，不再僅看85%總量；保留PG 30分鐘冷卻、每檔每日3次與60秒行情不抓歷史Kbar。Flutter新增「重查缺口」（前端5分鐘防連按）；長期首屏加入最新正式收盤、比較日漲跌點數／百分比、融資與法人日期摘要，內嵌長明細表改成按需底層明細，重試失敗來源可按「更新資料」，無本人追蹤改顯示狀態而非整塊消失。沒有新資源／migration／行情來源／Jobs／Scheduler／IAM／Owner 資料變更。
- [x] **全量 CI／不可變 Release**：Python 2,179 PASS、Flutter analyze／tests／Web build及四 GHCR digest [#42794861330](https://github.com/tommylin15/janus-omniforge/actions/runs/42794861330) PASS，固定原始碼 `ac9e0309302248eabcc8d7a6553d479cacf2f828`。第一次 Release [#42793337045](https://github.com/tommylin15/janus-omniforge/actions/runs/42793337045) 因舊 mock 仍使用總量 query 而 FAIL，已修正並以新版全量驗收通過；歷史FAIL不塗改。
- [x] **既有 Dev 100% 切流**：0% Candidate [#42795775968](https://github.com/tommylin15/janus-omniforge/actions/runs/42795775968) PASS → OAuth／Owner／Admin／MCP／市場報價 parity [#42796075164](https://github.com/tommylin15/janus-omniforge/actions/runs/42796075164) PASS → 可回復 API-only 100% [#42796276597](https://github.com/tommylin15/janus-omniforge/actions/runs/42796276597) PASS，原現役 `6a61ca534bb19b6298e4a62bc22f700f4bd525c2` 留作 rollback。
- [x] **獨立 Live 讀回**：[ #42796710267 ](https://github.com/tommylin15/janus-omniforge/actions/runs/42796710267) `API_LIVE_READBACK_PASS`；單一 active 100% Ready、build-id 精確等於上述 SHA、不可變 digest、公開行情 HTTP 200、匿名 Owner／Admin 拒絕、GCP mutation 0。加權指數正式歷史 30 期；官方融資 10 期（截至2026-11-09）、法人3類（資料日2026-11-10）、兩者 available；完整缺失或需重查的分鐘不假補，User App 已正式切流。
- [x] **Owner 手機視覺／真盤中正向 UAT（2026-12-07 使用者回報 PASS）**：使用者於 2026-12-07 明確回覆「3.今日頁盤中即時行情、Shioaji Singleflight 與雙 Tab 表現 ,驗收OK」，記為 **USER_REPORTED_PASS** 結案。**邊界聲明**：未附逐分鐘 PG Kbar 筆數對照機器讀回或畫面截圖，獨立逐分鐘 PG row count 仍為 `UNKNOWN`。

## 2026-11-10｜持股四欄對齊避免重疊（依手機截圖；Dev 工程、Runtime 與 Owner UAT PASS（2026-12-07））

- [x] **UI／測試**：手機持股四欄「股票／現價／當日損益／總損益」沿用 25:23:25:27 同比例；表頭、主數字和副資訊改為共用橫列對齊，內容欄左右各保留 3px，成本與每股當日增減（%）不再視覺貼合。名稱 16.5px、現價 19px、股數 12px、成本 11.5px、當日增減 12px；長數字在各欄自行等比縮放，維持紅漲綠跌及現有財務數字，未改 API、Owner 或計算。Flutter 全量分析、widgets、Web build [#42757584970](https://github.com/tommylin15/janus-omniforge/actions/runs/42757584970) PASS，含 390px 密集大額與 320px 放大字體、相鄰欄間距幾何測試。
- [x] **Release 與 Dev Runtime**：固定四 GHCR Release [#42757920981](https://github.com/tommylin15/janus-omniforge/actions/runs/42757920981) PASS（真實來源 `6a61ca534bb19b6298e4a62bc22f700f4bd525c2`）；Dev 0% Candidate [#42759310235](https://github.com/tommylin15/janus-omniforge/actions/runs/42759310235) PASS → OAuth／Owner／Admin／MCP 與公開行情 parity [#42759529462](https://github.com/tommylin15/janus-omniforge/actions/runs/42759529462) PASS → 可回復 API-only 100% [#42780637407](https://github.com/tommylin15/janus-omniforge/actions/runs/42780637407) PASS → 獨立唯讀 runtime [#42780879663](https://github.com/tommylin15/janus-omniforge/actions/runs/42780879663) `API_LIVE_READBACK_PASS`：現役 100%、build-id 精確相等、公開行情 200 且非空、匿名 Owner 拒絕、`gcp_mutations=0`。前版 `d7df1aa4f21427d99b0fb024c5cb502e381fb118` 保留回復；未更動 Jobs／Scheduler／PG／IAM／Owner 資料。
- [x] **Owner 本人手機目視（2026-12-07 使用者回報 PASS）**：使用者於 2026-12-07 明確回覆「4.手機 UI 字級與持股四欄視覺排版  ,驗收OK」，記為 **USER_REPORTED_PASS** 結案（未附新手機截圖，截圖留存為 `UNKNOWN`）。


## 2026-11-10｜首頁大盤漲跌摘要＋持股當日增減數無符號（Dev 已發布；Owner UAT PASS（2026-12-07））

- [x] **CODE／UI**：今日大盤摘要可直接看 TAIEX 指數、同日漲跌點數及百分比；同筆報價前收、報價時間／狀態或具日期來源的前一正式 Core 收盤才可計算，缺值不可造漲跌。持股總損益百分比移除尾隨「參考」；當日損益 18px 金額下方改為 **13px 每股當日漲跌數（幅度%）**，例如 `1.50（1.25%）`，兩個量均不出現 `+`/`−`、只以台股紅漲綠跌、平盤中性色區分。持股四欄改頂端對齊，保留非即時 Tooltip 及原損益計算。詳見 [UI 契約](ui/user-app.md)。
- [x] **Flutter 全量測試／正式 Release**：Flutter analyze、widget tests（上漲／下跌顏色、同排、缺值、大盤可信前收、漲跌點數與百分比）及 Web build [#42754292599](https://github.com/tommylin15/janus-omniforge/actions/runs/42754292599) PASS；selective CI [#42754292310](https://github.com/tommylin15/janus-omniforge/actions/runs/42754292310) PASS；Python＋Flutter＋四 GHCR 固定映像／digest [#42754592473](https://github.com/tommylin15/janus-omniforge/actions/runs/42754592473) PASS，實際不可變 Release source SHA `d7df1aa4f21427d99b0fb024c5cb502e381fb118`。
- [x] **Dev 切流與 Live 收據**：0% 候選 [#42755286361](https://github.com/tommylin15/janus-omniforge/actions/runs/42755286361) PASS → OAuth／Owner／Admin／MCP 及公開行情 parity [#42755482662](https://github.com/tommylin15/janus-omniforge/actions/runs/42755482662) PASS → API-only 可回復 100% [#42755637698](https://github.com/tommylin15/janus-omniforge/actions/runs/42755637698) PASS → 獨立唯讀 [#42755780823](https://github.com/tommylin15/janus-omniforge/actions/runs/42755780823) `API_LIVE_READBACK_PASS`：現役 100%、`/app/build-id.txt` 對應固定 SHA、公開行情 HTTP 200 且非空、匿名 Owner 拒絕、`gcp_mutations=0`。舊版本 `219b6a1e85c5d5ee5b57a53d57a42b0b25f2198c` 保留 rollback，無批次／Scheduler／PG／IAM／Owner 寫入。
- [x] **Owner 手機視覺 UAT（2026-12-07 使用者回報 PASS）**：使用者於 2026-12-07 明確回覆「4.手機 UI 字級與持股四欄視覺排版  ,驗收OK」，記為 **USER_REPORTED_PASS** 結案（未附實機截圖，視覺截圖留存為 `UNKNOWN`）。


## 2026-11-10｜持股股數／損益字級、首頁分鐘圖柔和與資訊上移（已發布，Owner 手機 UAT 已回報完成（2026-12-07））

- [x] **UI/CODE／SPEC**：持股清單股票欄取消重複代號、僅顯示完整股數，長股數在欄內等比縮放；當日／總損益金額與百分比 Text 同 18px 並保留紅綠色、四欄同排。今日與關注共用分鐘圖線寬 2.7→1.7px、只對真實連續分鐘段增加淡底與細輔助線；最新／觀測最高／觀測最低價、時間及幅度移到圖上方，支援點擊／滑動選擇、短暫真實新分鐘點強調；資料缺口與量能來源仍如實呈現，冗長技術說明預設收合；沒有更改 Shioaji/行情輪詢。已更新 [UI 契約](ui/user-app.md)。
- [x] **Flutter 測試與 Release**：長股數 FittedBox viewport test 修正初版測錯 intrinsic Text width 的斷言；新增 390px／長股數／損益同字級／圖上方三項數字與資料說明收合等 widget tests。Flutter 全量分析、測試、Web build [#42749454063](https://github.com/tommylin15/janus-omniforge/actions/runs/42749454063) PASS；固定 Python＋Flutter＋四 GHCR 映像＋digest [#42749743428](https://github.com/tommylin15/janus-omniforge/actions/runs/42749743428) PASS。發布實際 head SHA `219b6a1e85c5d5ee5b57a53d57a42b0b25f2198c`。
- [x] **Dev 0% → Auth/行情 → 100% → 獨立 Runtime PASS**：0% Candidate [#42750587323](https://github.com/tommylin15/janus-omniforge/actions/runs/42750587323) PASS，權限與行情 parity [#42750805643](https://github.com/tommylin15/janus-omniforge/actions/runs/42750805643) PASS，API-only 100% [#42750939949](https://github.com/tommylin15/janus-omniforge/actions/runs/42750939949) PASS，獨立唯讀 [#42751111497](https://github.com/tommylin15/janus-omniforge/actions/runs/42751111497) API_LIVE_READBACK_PASS：現役 100%、build-id 精確對應固定 SHA、公開行情 200、未登入 Owner 受拒、gcp_mutations=0；保留舊版 `dcfaed5d5912172223f9f334ea1fede7deb5a125` rollback。第 1 次 Candidate [#42750456512](https://github.com/tommylin15/janus-omniforge/actions/runs/42750456512) 因誤用文件 commit SHA 而被安全 gate 阻擋、未切流，已修正至真實 Release head SHA 並完整重驗，並未放寬 gate。
- [x] **Owner 手機視覺 UAT（2026-12-07 使用者回報 PASS）**：使用者於 2026-12-07 明確回覆「3.今日頁盤中即時行情、Shioaji Singleflight 與雙 Tab 表現 ,驗收OK」與「4.手機 UI 字級與持股四欄視覺排版  ,驗收OK」，記為 **USER_REPORTED_PASS** 結案（未附實機截圖，畫面證據留存為 `UNKNOWN`）。
- **不在本次範圍**：不改 Jobs／Scheduler／PG／IAM／Owner 帳本／模型數字／報價來源或增加付費 GCP。


## 2026-11-10｜持股清單改回同排四欄（本輪優先；Owner 手機 UAT PASS（2026-12-07））

- [x] **UI/CODE**：覆蓋前版上下分層卡，每檔改為「股票｜現價｜當日損益｜總損益」同一橫列；主要數字 17–20px，股數／成本／報酬率留在各欄的小字下方，保留原始精確值、漲跌停柔和底色、缺值與點入個股；不新增橫向捲動。已寫入 Flutter main，主程式 [70ea247](https://github.com/tommylin15/janus-omniforge/commit/70ea2475002078485629a3faa000f0e727555511)。
- [x] **全量 CI／Release**：390px 同排幾何與 320px 放大字體 regression test，Flutter 靜態分析／test／Web build [#42741643378](https://github.com/tommylin15/janus-omniforge/actions/runs/42741643378) PASS；固定來源 `dcfaed5d5912172223f9f334ea1fede7deb5a125`，Python／Flutter／四個 GHCR digest [Release #42741975318](https://github.com/tommylin15/janus-omniforge/actions/runs/42741975318) 全 PASS。
- [x] **Dev 100% 切流與獨立 Live PASS**：固定 0% Candidate [#42744305103](https://github.com/tommylin15/janus-omniforge/actions/runs/42744305103) → OAuth／Owner／Admin／MCP／公開盤中行情 parity [#42744533202](https://github.com/tommylin15/janus-omniforge/actions/runs/42744533202) → 可回復 API-only 100% [#42744710766](https://github.com/tommylin15/janus-omniforge/actions/runs/42744710766) → 獨立唯讀 Runtime [#42744905355](https://github.com/tommylin15/janus-omniforge/actions/runs/42744905355) 全 PASS。現役單一 100% Ready、GHCR immutable digest／build-id 對應 `dcfaed5d5912172223f9f334ea1fede7deb5a125`，公開股價 200、未登入 Owner 隔離、GCP/Owner mutation=0。保留前版 `2b7e50d83cd3cb6d9f5d4f12fdc0d7b0e64a1547` 回復入口；Jobs、Scheduler、DB、IAM 未變。**工程切流與獨立線上驗收完成**。
- [x] **Owner 手機驗收（2026-12-07 使用者回報 PASS）**：使用者於 2026-12-07 明確回覆「4.手機 UI 字級與持股四欄視覺排版  ,驗收OK」，記為 **USER_REPORTED_PASS** 結案（未附實機截圖，畫面證據留存為 `UNKNOWN`）。


## 2026-11-10｜手機大字級與單檔資訊聚焦（已發布，Owner 畫面 UAT 已回報完成（2026-12-07））

- [x] **CODE／SPEC**：今日單一含 ETF 選股器、次要大盤圖按需、分鐘與買賣五檔共用切換區；關注圖表優先／管理下沉；持股大字卡（後續已由本頁上方 2026-11-10 同排四欄新版覆蓋）。**正常捲動保留**，僅改善資訊優先級，詳細見 [User UI](ui/user-app.md)。
- [x] **Flutter 全量與固定 Release**：[Flutter #42738741651](https://github.com/tommylin15/janus-omniforge/actions/runs/42738741651) PASS；固定 2b7e50d83cd3cb6d9f5d4f12fdc0d7b0e64a1547 的四映像 [GHCR #42738969612](https://github.com/tommylin15/janus-omniforge/actions/runs/42738969612) PASS。
- [x] **Dev Candidate → Auth/行情 → API-only 100% → 唯讀 Live**：[0% #42739680653](https://github.com/tommylin15/janus-omniforge/actions/runs/42739680653)、[Boundary #42739933792](https://github.com/tommylin15/janus-omniforge/actions/runs/42739933792) attempt 2、[Promote #42740369550](https://github.com/tommylin15/janus-omniforge/actions/runs/42740369550)、[Readback #42740540025](https://github.com/tommylin15/janus-omniforge/actions/runs/42740540025) 全 PASS；未更動 Jobs／Scheduler／PG／Owner 資料。
- [x] **Owner 手機視覺 UAT（2026-12-07 使用者回報 PASS）**：使用者於 2026-12-07 明確回覆「4.手機 UI 字級與持股四欄視覺排版  ,驗收OK」，記為 **USER_REPORTED_PASS** 結案（未附實機截圖，畫面證據留存為 `UNKNOWN`）。


## 已結案｜今日首頁兩個 Tab 與自動縮放分時線｜Owner UAT PASS（2026-11-06；2026-12-07 回報結案）

- [x] **UI／CODE**：首頁上方固定「盤中變化／長期觀察」切換。盤中變化只放加權指數即時行情、09:00–13:30 分鐘圖、選股與單張個股分鐘圖、買賣五檔；長期觀察放 5／20／30 日官方收盤指數、融資近兩週、法人官方資金流、本人追蹤與研究狀態。只在進入長期 Tab 讀其 API；切回盤中才恢復原本有界 60 秒行情讀取，不建立另一組 Scheduler／批次。
- [x] **分鐘圖動態軸**：上下 Y 軸不再以昨天收盤 ±10%／對稱幅度固定，而以當日已觀測價格最高、最低及經驗證的昨收 0% 為範圍，附加小量 padding、最小顯示區間防止放大噪音；X 軸固定 09:00–13:30、缺 K 棒不連假線、紅漲綠跌保留。
- [x] **券商分鐘量來源 CODE**：僅從 Shioaji simulation-only 的真正 `api.kbars` `Volume` 欄位一路經 Proxy／API／版本化 migration 079 寫入 `control.operational_session_kbars.volume`，來源缺值保留 null。只在真 `shioaji_kbars` minute row 顯示圖下的量能柱，不拿 Quote 採樣數、委買五檔量、總成交量均分來填造。因券商單位未在現役資料契約核定，顯示「券商原始單位」而非假裝成交張數。
- [x] **CI／Proxy／migration PASS**：Flutter 全量 [#42171993798](https://github.com/tommylin15/janus-omniforge/actions/runs/42171993798)、Shioaji simulation-only Proxy 部署 [#42171459704](https://github.com/tommylin15/janus-omniforge/actions/runs/42171459704)、PG migration 079 Dev 真執行／讀回 [#42171720754](https://github.com/tommylin15/janus-omniforge/actions/runs/42171720754)、完整 Python＋Flutter／4 GHCR digest Release [#42172490074](https://github.com/tommylin15/janus-omniforge/actions/runs/42172490074) 均 PASS，固定 source `1f18915c2a91222d009c65a171fb1c641c44642d`。早期 Release [#42172072665](https://github.com/tommylin15/janus-omniforge/actions/runs/42172072665) 因舊測試斷言 1 FAIL（其餘 2173 PASS），修正後全量重跑 PASS，歷史 FAIL 不改寫。
- [x] **Dev API/App 發布／現役唯讀讀回 PASS**：0% Candidate [#42173114571](https://github.com/tommylin15/janus-omniforge/actions/runs/42173114571) → Auth／行情 parity [#42173332672](https://github.com/tommylin15/janus-omniforge/actions/runs/42173332672) → API-only 100% Promotion [#42173514753](https://github.com/tommylin15/janus-omniforge/actions/runs/42173514753) → 獨立 Runtime [#42173680941](https://github.com/tommylin15/janus-omniforge/actions/runs/42173680941) 全部 PASS：active 100%、build-id 固定 SHA `1f18915c2a91222d009c65a171fb1c641c44642d`、公開行情 200、Owner 匿名隔離、GCP mutation 0；保留 rollback、不變更 Jobs／Scheduler／IAM／Owner 資料。
- [x] **Owner UAT 已回報完成（2026-12-07）**：使用者於 2026-12-07 明確回覆「3.今日頁盤中即時行情、Shioaji Singleflight 與雙 Tab 表現 ,驗收OK」，記為 **USER_REPORTED_PASS** 結案（已通過的 V5 五檔與 V6 分鐘回補併同結案；未附實機截圖或機器讀回，仍為 `UNKNOWN`）。


## 已結案｜今日持股／大盤分鐘線缺口修復｜Owner UAT PASS（2026-11-06）

- [x] **根因與 SPEC**：2327 與 TAIEX 最新孤立分鐘點，原前端兩小時去重及 PostgreSQL 90 分鐘冷卻，頁面再次開啟仍可能無法補收後段 Kbar。[V6 規格](spec/today-live-home-2026-11-04.md)。
- [x] **CODE（待發版）**：只在進頁／回前景／切換標的嘗試歷史 1 分 K；去重 slot 縮至 30 分鐘；PG 跨 Owner 共用原子 claim、每檔每天 3 次上限保持，冷卻 30 分鐘；每 60 秒盤中讀價不呼叫歷史補收。真無資料不連假線。
- [x] **CI／固定 Release**：Flutter [#42152043926](https://github.com/tommylin15/janus-omniforge/actions/runs/42152043926) PASS；完整 Python＋Flutter／四 GHCR 映像 digest Release [#42152171609](https://github.com/tommylin15/janus-omniforge/actions/runs/42152171609) PASS，immutable source `7a2100dd203328792d1d35af87413e9dfc8a4f8b`。
- [x] **Dev 候選／Auth／100% 切流**：0% Candidate [#42152812792](https://github.com/tommylin15/janus-omniforge/actions/runs/42152812792) PASS；OAuth 與公開行情 parity [#42152981514](https://github.com/tommylin15/janus-omniforge/actions/runs/42152981514) PASS；API/App-only 100% [#42153121460](https://github.com/tommylin15/janus-omniforge/actions/runs/42153121460) PASS，未更動 Jobs、Scheduler、Owner 持股資料與 IAM。
- [x] **獨立現役唯讀回驗**：[ #42153300173 ](https://github.com/tommylin15/janus-omniforge/actions/runs/42153300173) `API_LIVE_READBACK_PASS`，固定 build-id `7a2100dd203328792d1d35af87413e9dfc8a4f8b`，100% 流量，公開價格 HTTP 200，未登入 Owner 401/403，GCP mutation 0。這不是 Owner 登入當日 Kbar 覆蓋率的正向驗收。
- [x] **Owner 實機操作驗收 PASS（2026-11-06）**：使用者於新版 Dev App 回報「分鐘點正常回補了」，確認先前個股與大盤斷線的分鐘點回補功能正常。本工項依真實使用者操作驗收結案；未附逐分鐘 PG rows、券商回補數量或全交易日完整涵蓋率，不將正向功能驗收延伸為所有分鐘都完整。


## 已結案｜今日持股分鐘線下方五檔委託簿｜Owner UAT PASS（2026-11-06）

- [x] **SPEC／程式／UI**：[Today V5](spec/today-live-home-2026-11-04.md#v5買賣五檔按需面板2026-11-06)。今日頁選股後同一張分鐘線下方顯示 Shioaji BidAsk 五檔委買／委賣價量、兩邊總張數、相對量條與實際來源時間；手動刷新、跟隨切股、ETF 適用，無行情不造值。Shioaji `snapshots()` 僅最佳一檔，故完整五檔採 `QuoteType.BidAsk` 訂閱快取；不參與原 60 秒刷新、不呼叫任何下單方法。
- [x] **私有 Proxy／Owner API**：Shioaji Proxy `simulation=True`、單 Cloud Run 實例共用訂閱、130 秒需求租期、120 秒資料新鮮度、來源時間／交易市場檢查；Owner OAuth 限正股數 TWD 現有持股 `GET /api/v1/me/portfolio/order-book`；未持有 404、未登入 401／403；不新增資料表、Scheduler、Job 或付費資源。Proxy [部署 #42148419484](https://github.com/tommylin15/janus-omniforge/actions/runs/42148419484) PASS。
- [x] **Flutter／整合／完整 Release**：Flutter [#42149261653](https://github.com/tommylin15/janus-omniforge/actions/runs/42149261653) PASS、固定全量 Python＋Flutter／GHCR digest [#42149287772](https://github.com/tommylin15/janus-omniforge/actions/runs/42149287772) PASS，固定 source SHA `c4a30876e544629e82089c65130e1b6f5062caa3`。早期五檔面板括號編譯錯誤 [#42148815439](https://github.com/tommylin15/janus-omniforge/actions/runs/42148815439) FAIL 為歷史，後已修復，未推失敗版。
- [x] **Dev API/App 發布**：0% [#42149960939](https://github.com/tommylin15/janus-omniforge/actions/runs/42149960939) PASS → OAuth／公開盤中來源 parity [#42150196571](https://github.com/tommylin15/janus-omniforge/actions/runs/42150196571) PASS → API-only 100% [#42150459206](https://github.com/tommylin15/janus-omniforge/actions/runs/42150459206) PASS；保留前版 rollback，不改 Jobs／Scheduler／IAM／帳本。獨立現役 build-id／匿名 Owner 五檔邊界讀回 [#42150855735](https://github.com/tommylin15/janus-omniforge/actions/runs/42150855735) **PASS**：100% 固定 source SHA、真 GHCR digest、公開 market-home 200、未登入五檔 Owner API 401/403、未更動 GCP。
- [x] **Owner 實機操作驗收 PASS（2026-11-06）**：使用者於新版 Dev App 回報「五檔買賣也有了」，確認分鐘圖下方的委買／委賣五檔介面已成功顯示。本工項按 Owner 實際功能驗收結案；未提供每一檔的逐筆數量、手動刷新前後比較或異常／過時來源畫面，這些未觀察情境不擴大宣稱測試 PASS。


## P0｜今日持股走勢聚焦與歷史分鐘缺口回補（2026-11-05）

- [x] **SPEC／程式／畫面去重**：一般股優先橫向精簡選股列，ETF 預設收合，左右箭頭單張走勢圖切換；移除今日頁重複持股大卡、現金／資產合計，成本市值及損益仍留持股／記帳，研究留個股詳情。[Today V4](spec/today-live-home-2026-11-04.md)／[UI](ui/user-app.md)。
- [x] **回補實作及來源分離**：Shioaji simulation=True 既有私有 Proxy 當日歷史 1 分 K；另存三天，跨使用者 PG 原子 claim 限單檔日最多 3 次、每次相隔至少 90 分鐘。初開頁／選股受控觸發，前景每 60 秒刷新不抓 K 棒。歷史分鐘棒不是即時報價，缺值不補假價。
- [x] **Proxy／Dev PG 078**：Proxy [#41966301190](https://github.com/tommylin15/janus-omniforge/actions/runs/41966301190) PASS；078 獨立 K 棒與 claim [#41967217662](https://github.com/tommylin15/janus-omniforge/actions/runs/41967217662) PASS（traffic_changed=false、image_changed=false）。
- [x] **完整 Python／Flutter／GHCR Release**：[ #41967569050 ](https://github.com/tommylin15/janus-omniforge/actions/runs/41967569050) PASS，固定來源 SHA 2568fff9387641e66fd94e407c165008927339b1。
- [x] **Dev 0%／OAuth＋行情→100% API-only／正式 Runtime**：[Candidate #41977604689](https://github.com/tommylin15/janus-omniforge/actions/runs/41977604689)、[Boundary #41977858776](https://github.com/tommylin15/janus-omniforge/actions/runs/41977858776)（當日 off-session 2330／TAIEX 正向、未登入 Owner/Admin 拒絕）、[100% Promotion #41978064187](https://github.com/tommylin15/janus-omniforge/actions/runs/41978064187)、[獨立 API build-id／GHCR／Public Runtime #41978285931](https://github.com/tommylin15/janus-omniforge/actions/runs/41978285931) 全部 PASS。沿用 rollback 舊 revision，不改 Jobs、Scheduler、IAM、Owner ledger。
- [x] **歷史 1 分 K 回補｜Owner 正向操作 PASS（2026-11-06）**：使用者於已上線的既有 Dev Janus App 親自驗收並明確回報「驗收成功，有回補分鐘點」。這是正式 Owner 畫面能顯示歷史分鐘點回補的正向 UAT 收據，修正先前誤以 CI WIF `identity_token:CalledProcessError` 必然阻擋 Runtime 的判斷。受控資料路徑為 `Owner App → Janus API → IAM-private Shioaji Proxy /kbars → Shioaji simulation=True → control.operational_session_kbars`，不擴張 IAM、不新增排程或付費資源；保留 Kbar/即時觀測來源分離、三天保留、每檔 90 分鐘及日三次限額。前次 CI WIF 探針 [#41978756355](https://github.com/tommylin15/janus-omniforge/actions/runs/41978756355)、[#41978937184](https://github.com/tommylin15/janus-omniforge/actions/runs/41978937184) 仍維持歷史 FAIL，不因 Owner UAT 成功改寫。
- [x] **獨立 DB 讀回證據 PASS（2026-12-07）**：透過 `.github/workflows/ops-dev-readback-l150-l189-l39.yml` Run [#47817574348](https://github.com/tommylin15/janus-omniforge/actions/runs/47817574348)（`exec=janus-ingestion-core-z9fj9`，`SET TRANSACTION READ ONLY`）完成獨立實庫讀回 PASS：`control.operational_session_kbars` 共 `88` 筆（`distinct_symbols=2`、`volume_non_null_rows=88`、`2026-12-07 01:00:00+00`～`01:43:00+00`：`2308` 44 筆／volume 44、`TAIEX` 44 筆／volume 44）；`control.operational_kbar_backfill_state` 顯示 `2308`（`trade_day=2026-12-07`、`attempts=1`、`last_status=available`、`last_saved=44`、`completed_at=2026-12-07 01:44:36.057183+00`）與 `TAIEX`（`trade_day=2026-12-07`、`attempts=1`、`last_status=available`、`last_saved=44`、`completed_at=2026-12-07 01:44:35.440979+00`）；即時分鐘表 `operational_index_minutes=23` 筆、`operational_symbol_minutes=117` 筆（`sources=["shioaji","twse_mis"]`）。**邊界聲明**：本收據證實受控 Kbar 回補表、狀態機與真實量能欄位正常運作，不推論全體持股或全交易日 270 分鐘皆已完整覆蓋。
- [x] **Owner 行動版交互 UAT 已回報完成（2026-12-07）**：繼 2026-11-06 確認歷史分鐘點回補後，使用者於 2026-12-07 明確回覆「3.今日頁盤中即時行情、Shioaji Singleflight 與雙 Tab 表現 ,驗收OK」，記為 **USER_REPORTED_PASS** 結案（未附逐項畫面／分鐘覆蓋率機器收據，維持 `UNKNOWN`）。


## P0｜今日盤中進度圖 V3｜固定時段、0% 前收、漲紅跌綠、3 天保留（2026-11-05）

- [x] **SPEC／程式**：大盤、Owner 個股均以 09:00–13:30 固定分鐘時軸，0% 為前一正式收盤、漲紅跌綠、缺分鐘斷線，圖下方顯示「觀測高／低／最新」的 HH:mm、價位與漲跌幅；缺有效前收不虛構基準。完整規格：[V3 SPEC](spec/today-intraday-progress-v3.md)。
- [x] **3 天保留**：個股已採正常新分鐘寫入時清理 >72h，大盤新增 migration 077 與同樣寫入時清理；未開啟 App 不啟動獨立掃描，也不刪正式日線。Dev 077 [#41953905383](https://github.com/tommylin15/janus-omniforge/actions/runs/41953905383) PASS，`traffic_changed=false`、`image_changed=false`。注意這代表權限與 migration 成功，不代表已量測實際刪除筆數；需下一次有效 TAIEX 分鐘寫入／PG 讀回驗證。
- [x] **CI／整合固定映像**：首版 V3 全量 [#41954052815](https://github.com/tommylin15/janus-omniforge/actions/runs/41954052815) PASS；整合 0050 ETF 昨收、部分當日損益修復與 QuoteRouter 刷新後時間校準的最新版 [#41955809660](https://github.com/tommylin15/janus-omniforge/actions/runs/41955809660) 全量 Python＋Flutter＋四 GHCR digest PASS，固定來源 `c709505e6ed40383d7a8ea9abd1d83885264d391`。
- [x] **Dev 0% Candidate／OAuth＋行情比較**：[#41956487907](https://github.com/tommylin15/janus-omniforge/actions/runs/41956487907) PASS；[#41956821613](https://github.com/tommylin15/janus-omniforge/actions/runs/41956821613) PASS，同日 2330 與 TAIEX 合法盤中報價、Owner 匿名負向權限保護。較早 V2 Candidate [#41947903015](https://github.com/tommylin15/janus-omniforge/actions/runs/41947903015) 的 `stale` 失敗已由新版讀取時鐘修正且候選比較通過，舊失敗保留歷史收據，不能宣稱舊版本 PASS。
- [x] **Dev API-only 100% 切流＋Runtime 讀回**：[#41957458415](https://github.com/tommylin15/janus-omniforge/actions/runs/41957458415) PASS、[#41958036713](https://github.com/tommylin15/janus-omniforge/actions/runs/41958036713) PASS，正式來源 `c709505e6ed40383d7a8ea9abd1d83885264d391`、固定 digest、100% traffic、公開行情 200／真資料；Jobs、Scheduler 與 IAM 未變動，既有回復路徑保留。**不是 0% Candidate 狀態**。
- [x] **V3 Owner 盤中 UAT 已回報完成（2026-12-07）**：使用者於 2026-12-07 明確回覆「3.今日頁盤中即時行情、Shioaji Singleflight 與雙 Tab 表現 ,驗收OK」，記為 **USER_REPORTED_PASS** 結案。**邊界聲明**：TAIEX 3 天清理首次 PG row count 機器讀回及逐筆刷新紀錄尚未實測收集，仍維持 `UNKNOWN`，不冒充機器驗證 PASS。

## 已結案｜今日首頁 V2｜一般股優先、ETF 收合、融資兩週與法人金流｜Owner UAT PASS（2026-11-05；2026-12-07 回報結案）

- [x] **SPEC／程式與 Flutter／Python tests**：持股一般股全列雙欄，ETF 下方收合；上市市場 TWSE MI_MARGN 近 10 個有資料交易日融資額／每日變動及 BFI82U 三大法人買賣超現金流／前日差額。[V2 SPEC](spec/today-live-home-2026-11-04.md)。Flutter [#41946245602](https://github.com/tommylin15/janus-omniforge/actions/runs/41946245602)、Python [#41946245596](https://github.com/tommylin15/janus-omniforge/actions/runs/41946245596) PASS。
- [x] **同版發布／驗收**：已隨包含 V2+V3+0050 的 `c709505e6ed40383d7a8ea9abd1d83885264d391` 固定映像經 [全量 Release #41955809660](https://github.com/tommylin15/janus-omniforge/actions/runs/41955809660)、[0% Candidate #41956487907](https://github.com/tommylin15/janus-omniforge/actions/runs/41956487907)、[Auth Gate #41956821613](https://github.com/tommylin15/janus-omniforge/actions/runs/41956821613)、[API-only 100% 切流 #41957458415](https://github.com/tommylin15/janus-omniforge/actions/runs/41957458415)、[公開 Runtime 讀回 #41958036713](https://github.com/tommylin15/janus-omniforge/actions/runs/41958036713) 均 PASS。
- [x] **Owner 正向畫面 UAT 已回報完成（2026-12-07）**：使用者於 2026-12-07 明確回覆「3.今日頁盤中即時行情、Shioaji Singleflight 與雙 Tab 表現 ,驗收OK」，記為 **USER_REPORTED_PASS** 結案。**邊界聲明**：未附獨立籌碼官方數值對帳收據或畫面截圖，該等機器對帳細節仍為 `UNKNOWN`。


## 已結案｜今日首頁即時線圖重構｜Dev 程式／測試／部署／Owner UAT PASS（2026-11-04；2026-12-07 回報結案）

- [x] SPEC：移除過期「今天值得看」與盤前／盤後卡；今日頁預設加權指數盤中分鐘線、觀測高低時間／區間位階；持股前三檔摘要、可選個股分鐘線。正式規格見 [今日首頁 V1](spec/today-live-home-2026-11-04.md)。
- [x] CODE：沿用 Shioaji `simulation=True`、QuoteRouter 共享 60 秒 TTL／PG singleflight；新增 `076_operational_stock_minutes`、Owner-only `/portfolio/intraday` 與 Flutter 今日畫面，改用分鐘觀測極值而非虛構全天高低。
- [x] TEST：Flutter 全量 149 項 [#41807675862](https://github.com/tommylin15/janus-omniforge/actions/runs/41807675862) PASS，含舊卡片移除、真實分鐘點高低、持股畫面降級。Python 全量＋Flutter build＋四映像固定 GHCR Full Release [#41807949511](https://github.com/tommylin15/janus-omniforge/actions/runs/41807949511) PASS，固定程式來源 `daaa49b286c12f00034ef9dddd90897141080403`。本版**只切 API/App**，四個 Jobs 仍沿用既有服務版本。
- [x] DEV MIGRATION：076 [#41807779405](https://github.com/tommylin15/janus-omniforge/actions/runs/41807779405) PASS，既有 ingestion Job 套用，`traffic_changed=false`、`image_changed=false`，不改 Owner 帳本、模型或排程。
- [x] DEPLOY：0% GHCR Candidate [#41808789288](https://github.com/tommylin15/janus-omniforge/actions/runs/41808789288) PASS、OAuth／Owner 負向邊界 [#41808975077](https://github.com/tommylin15/janus-omniforge/actions/runs/41808975077) PASS、API-only 100% Promotion [#41809140720](https://github.com/tommylin15/janus-omniforge/actions/runs/41809140720) PASS，保留前一版 `60b10da3e2ed4a5b5de3933e592cd8c246f0dcb8` 作 rollback。
- [x] 獨立無寫入 Runtime [#41809409248](https://github.com/tommylin15/janus-omniforge/actions/runs/41809409248) PASS：正式 URL 100% 來源與 immutable image、健康檢查、公開 market-home 資料結構、未登入 Owner 分鐘線 401/403 保護；`owner_authenticated_positive=NOT_VERIFIED` 不作假。
- [x] **Owner 盤中 UAT 已回報完成（2026-12-07）**：使用者於 2026-12-07 明確回覆「3.今日頁盤中即時行情、Shioaji Singleflight 與雙 Tab 表現 ,驗收OK」，記為 **USER_REPORTED_PASS** 結案（未附逐分鐘原始行情或畫面截圖，機器收據仍為 `UNKNOWN`）。


## 已結案｜ETF 可交易名冊／0050 新增交易｜程式／Dev 發布／Owner 驗收 PASS（2026-11-04）

- [x] SPEC／CODE：ETF 與一般股票共用交易／關注標的搜尋，本地名冊優先、查無再查 TWSE OpenAPI／ISIN；ETF 不因登錄而混入普通股模型研究母體。詳見 [ETF 名冊規格](spec/etf-tradeable-catalog.md)。
- [x] Python／Flutter 與整版 GHCR Release [#41787167591](https://github.com/tommylin15/janus-omniforge/actions/runs/41787167591) PASS，固定發佈來源 `60b10da3e2ed4a5b5de3933e592cd8c246f0dcb8`。
- [x] Dev Migration 075 [#41786939582](https://github.com/tommylin15/janus-omniforge/actions/runs/41786939582) PASS；含官方確認的 0050／006208／00878 名冊種子，原交易資料未改寫。
- [x] API 零流量 Candidate [#41787850394](https://github.com/tommylin15/janus-omniforge/actions/runs/41787850394)、Auth／Owner 負向邊界 [#41788086913](https://github.com/tommylin15/janus-omniforge/actions/runs/41788086913)、Dev API 100% 切流 [#41788208137](https://github.com/tommylin15/janus-omniforge/actions/runs/41788208137) 均 PASS。
- [x] 四 Jobs rollout [#41788625133](https://github.com/tommylin15/janus-omniforge/actions/runs/41788625133) PASS；80 項 rollout 契約測試、固定映像與 rollback 基準保留。前次 [#41788439610](https://github.com/tommylin15/janus-omniforge/actions/runs/41788439610) 因 rollback digest 格式錯誤在執行前失敗，重試成功。
- [x] **Owner UAT 使用者確認 PASS（2026-11-04）**：使用者回覆「驗收完畢」，確認本次 ETF 新增交易功能可結案；未附各測項的獨立畫面／逐項收據，不把此口頭驗收延伸為官方來源故障注入、週期自然執行或所有市場商品的驗證。
- [x] **後續維運觀察｜TWSE／TPEx ETF 週同步修復、受控實機同步與實庫讀回 PASS（2026-12-07）**：經 Stage B1 [#47819495107](https://github.com/tommylin15/janus-omniforge/actions/runs/47819495107) 與 Stage B1.5 [#47821442078](https://github.com/tommylin15/janus-omniforge/actions/runs/47821442078) 唯讀診斷確認 `etf_catalog_sync_state.last_success_at` 原為 `null`（`last_count=0`），根因係 `packages/etf_catalog.py` 對 TWSE ISIN `market=2`（上櫃）誤用 `issuetype=I`（回傳 277 bytes 空頁）而非 `issuetype=3`（實測含 119 筆上櫃 ETF）。已依市場別映射 `_ISIN_ISSUE_TYPES = {"TWSE": "I", "TPEX": "3"}`、於 `runtime_entrypoint.py` 新增 `etf-catalog-sync` 受控入口與單元測試，隨固定來源 SHA **`addc53490e16395e5bdd4e45039632f6bb2ba27c`** 完成 Release [#47823919295](https://github.com/tommylin15/janus-omniforge/actions/runs/47823919295) → 四支盤後 Jobs Rollout [#47825669598](https://github.com/tommylin15/janus-omniforge/actions/runs/47825669598) PASS。透過 Run [#47829647640](https://github.com/tommylin15/janus-omniforge/actions/runs/47829647640)（`mode=controlled-etf-sync`）完成受控實機同步 PASS：首次執行（`exec=janus-ingestion-core-678th`、`status=succeeded`、`verified_count=395`、`duration_ms=10466`），第二次重跑驗證冪等跳過（`exec=janus-ingestion-core-28krp`、`status=skipped`、`reason=up_to_date`、`duration_ms=871`）；實庫唯讀讀回（`exec=janus-ingestion-core-hrls4`）確認 `control.etf_catalog_sync_state.last_count=395`、`last_success_at=2026-12-07 13:22:53.297914+00`、`control.official_instrument_identity_provenance`（`max_verified_on=2026-12-07`）包含 `BOND_ETF/twse_isin_etf=2`、`ETF/twse_isin_etf=116`、`ETF/twse_openapi_etf=277`（合計 `395` 檔），`control.stock_master` 同步涵蓋 `TPEX=12,561/12,561`、`TWSE=1,376/1,377`。**邊界聲明**：本項係以受控模式驗證週同步邏輯、寫庫與雙市場官方來源可達性；平日 18:30 台北 `unified-collection` 下次自然執行時將自動套用此修復。另 Stage B1.5 亦觀測到每日 `run_scheduled_collection()` 因 `day_trading`/`financing`/`securities_lending_short`/`institutional` 等子集失敗而呈 `COLLECTION_FAILED`（與 ETF 週同步隔離、屬獨立待查項目）。


## 已結案｜盤中 Shioaji simulation-only 統一接線與多人 singleflight｜Owner UAT PASS（2026-11-04；2026-12-07 回報結案）

- [x] 需求／SPEC：盤中僅前景／可見頁面 60 秒刷新；不新增 Scheduler／Job；強制 `simulation=True`、不允許下單；官方 Shioaji Quote 訂閱、TAIEX IX0001、來源時間與日期不可偽造。
- [x] CODE／TEST：Proxy `Shioaji(simulation=True)` 及 Quote Callback、Janus QuoteRouter／PG 跨實例 Singleflight、TAIEX 分時點、Flutter 前景按需更新；20 讀者同股僅一次上游刷新 **mock 並發測試 PASS**。完整 Python＋Flutter＋GHCR Release [#41784423406](https://github.com/tommylin15/janus-omniforge/actions/runs/41784423406) PASS，固定來源 `e413957d2bdbbf284a6c2680d7617b563a529de9`。
- [x] DEPLOY／獨立讀回：073 [#41772753209](https://github.com/tommylin15/janus-omniforge/actions/runs/41772753209)、074 [#41773449030](https://github.com/tommylin15/janus-omniforge/actions/runs/41773449030) PASS；Proxy Revision `shioaji-quote-proxy-00010-4lt` `max-instances=1` [#41782300793](https://github.com/tommylin15/janus-omniforge/actions/runs/41782300793) PASS；API 0% Candidate [#41785490464](https://github.com/tommylin15/janus-omniforge/actions/runs/41785490464)、Auth [#41785676133](https://github.com/tommylin15/janus-omniforge/actions/runs/41785676133)、API-only 100% 切流 [#41786193958](https://github.com/tommylin15/janus-omniforge/actions/runs/41786193958)、獨立 postcut [#41786464368](https://github.com/tommylin15/janus-omniforge/actions/runs/41786464368) PASS：`janus-api-00663-qiv` 現役 100%，保留舊版 `0139feff5bda7cfcbf4b9e4c90c6b13f784de44e` 作回復基準。Jobs／Scheduler／IAM 未改。
- [x] **Owner 盤中即時行情與 Shioaji Singleflight 驗收已回報完成（2026-12-07）**：使用者於 2026-12-07 明確回覆「3.今日頁盤中即時行情、Shioaji Singleflight 與雙 Tab 表現 ,驗收OK」，記為 **USER_REPORTED_PASS** 結案。**邊界聲明**：20 concurrent Session 實機壓力去重測試、CI 直接讀回私有 Proxy `/health` 實際 `simulation=true` 以及逐分鐘 PG row count 機器讀回均未實測取得，仍維持 `UNKNOWN`，不宣稱機器壓測 PASS（CI 身分不擴 IAM 維持）。



## P0｜Janus Shioaji 專屬報價轉發 API（asia-east1）｜部署與驗收（2026-11-04）

- [x] **架構移轉至 janus-omniforge**：建立專屬服務目錄 [`services/shioaji_quote_proxy/`](file:///home/tommylin15_gmail_com/.gemini/antigravity-cli/scratch/janus-omniforge/services/shioaji_quote_proxy/)，統一股市即時行情治理。
- [x] **憑證注入（零重複密鑰）**：Cloud Run 直接掛載既有 Secret Manager `janus-runtime-bundle:latest`，執行階段自動解析 `shioaji_api_key`、`shioaji_secret_key`。
- [x] **雙軌轉發設計**：以 Shioaji `Quote` 訂閱／共用快取為主軌，在地 TWSE MIS 為按需備援軌，提供 `/health`、`/quotes`、`/quote/{symbol}` 端點。
- [x] **私有 IAM 權限**：Cloud Run `--no-allow-unauthenticated`，授權 `postgres-vm@gen-lang-client-0593591102.iam.gserviceaccount.com` 與 `janus-user-api@gen-lang-client-0593591102.iam.gserviceaccount.com`。
- [x] **自動化發布與驗證**：建立工作流程 [`.github/workflows/deploy-shioaji-quote-proxy.yml`](file:///home/tommylin15_gmail_com/.gemini/antigravity-cli/scratch/janus-omniforge/.github/workflows/deploy-shioaji-quote-proxy.yml)，服務已在 `asia-east1` 正式上線（URL: `https://shioaji-quote-proxy-131494961796.asia-east1.run.app`），本機 VM 實測 `/quotes?symbols=2382,2327,5876` 取得即時報價 PASS。
- 完整設計與調用規範詳見 [Shioaji Quote Proxy SPEC](spec/shioaji-quote-proxy.md)。


## 已結案｜年度已實現損益快速路徑｜工程與 Owner UAT CLOSED／PASS（2026-11-03）

- [x] `GET /api/v1/me/journal/pnl` 走 PostgreSQL Owner 事件＋既有移動平均算法／版本化小快取，脫離 Iceberg／市場報價等待；同年度無交易確認後正常顯示 0，API 錯誤不能顯示 0。
- [x] `POST /api/v1/me/journal/recalculate` API 內直接計算，不另排 Cloud Run Job；原交易異動後 Private Mart 背景同步與其他報表保持不變。Flutter 拆開年度損益與歷史／背景佇列請求，修正台灣本年日期不使用未到來年底。
- [x] [完整 Release #41576348945](https://github.com/tommylin15/janus-omniforge/actions/runs/41576348945) → [0% Candidate #41577013912](https://github.com/tommylin15/janus-omniforge/actions/runs/41577013912) → [Auth Boundary #41577301941](https://github.com/tommylin15/janus-omniforge/actions/runs/41577301941) → [API-only 100% #41577418993](https://github.com/tommylin15/janus-omniforge/actions/runs/41577418993)，來源 `0139feff5bda7cfcbf4b9e4c90c6b13f784de44e`，均 PASS；Job／Scheduler／私有原始資料未更動。
- [x] **Owner 操作驗收（PASS_USER_CONFIRMED）**：2026-11-03 使用者在新版本完成部署後明確回報「驗收完成」。本次「年度已實現損益快速計算」的持股頁操作／手動年度損益重算，依使用者實機 UAT 結案；不另要求重複人工驗收。
- **效能數值邊界**：本次未取得冷／暖 API 與 Flutter 的 P50／P95 實際量測、精確每次回應時間或獨立數值對帳明細；因此不得宣稱達到 200ms／2 秒目標。此為未量測指標，不阻擋已通過的功能 UAT 結案；日後若要量化效能，另開獨立 benchmark。

詳細證據與限制見 [Operations](spec/operations-and-testing.md)。本項不重開已由使用者確認完成的七檔行情 UAT。


## P1｜個人策略、S/A/B/C與四時段報告｜工程已部署／PS-UAT 暫緩移出 Active TODO（2026-12-07）

本工項已完成定向測試、071 migration、GHCR 映像發布、0% 候選驗證與 100% 流量正式切換。目前 API 正式環境變數已啟用 `PERSONAL_STRATEGY_ENABLED=true`、`PERSONAL_RESEARCH_API_APPROVED=true`、`PERSONAL_RESEARCH_FLASH_MODELS=gemini-3.5-flash-lite`（策略 Worker 依使用者更正走 OmniAgent gateway 固定 Lite 路由）。

最新修復（2026-11-02）：參數草稿保存／跨分頁重開讀回與 OmniAgent gateway 接線已發布，source `5fdcdd92`、revision `janus-api-00650-koz`；[保存與 gateway 收據](archive/personal-strategy-draft-gateway-2026-11-02.md)、[前輪表單收據](archive/personal-strategy-settings-2026-11-02.md)。已結案工程移至收據；原 **PS-UAT**（真實生成／四報告驗收）依使用者 2026-12-07 指示暫緩移至 [Parking Lot](parking-lot.md#ps-uat-deferred-2026-12-07)（`DEFERRED_BY_OWNER` / `NOT_VERIFIED`），不以無模型連通通過取代。

- [x] PS-DOC：需求、三學派來源／適配、TradingAgents有限借鑑、AI實作與驗收指示。
- [x] PS-01-IMPL：PG策略版本／週額度、五選項、風險預覽、背景生成、私人原文種子與匯出程式。
- [x] PS-02-IMPL：ABC分組／手動調整／鎖定、S持股、週報明確sync、版本衝突及容量檢查程式。
- [x] PS-03-IMPL：四類手動背景工作、公開搜尋與私人合成分離、Flash-only、有限重試／checkpoint、正反論點與一致性輸出程式。
- [x] PS-04-IMPL：正式Web獨立策略頁、設定、唯讀MD卡片、移除持股筆記入口、每類3份與清理程式。
- [x] PS-VERIFY：依WI補寫與執行定向Python／PG／Flutter測試，包含競態、Owner隔離、模型協定、MD安全與頁面狀態全數通過。
  - Python 定向測試 15/15 PASS（CI [#41208042148](https://github.com/tommylin15/janus-omniforge/actions/runs/41208042148)、[#41208391151](https://github.com/tommylin15/janus-omniforge/actions/runs/41208391151)）。
  - PostgreSQL 071 migration 於 dev DB 套用成功並完成權限檢驗（[#41206561330](https://github.com/tommylin15/janus-omniforge/actions/runs/41206561330)）。
  - Flutter 140 個 widget 測試全數綠燈通過（[#41208391092](https://github.com/tommylin15/janus-omniforge/actions/runs/41208391092)）。
- [x] PS-DEPLOY：完整 Release、0% Candidate、Auth Boundary 及 100% 正式流量切換完成。
  - Full GHCR Release：[#41208739248](https://github.com/tommylin15/janus-omniforge/actions/runs/41208739248) PASS（api, private-pipeline, ingestion-core, intelligence-mart）。
  - 0% Candidate 部署：[#41209182824](https://github.com/tommylin15/janus-omniforge/actions/runs/41209182824) PASS，帶入環境變數設定。
  - Auth Boundary 檢驗：[#41209343742](https://github.com/tommylin15/janus-omniforge/actions/runs/41209343742) PASS，OAuth/私密 API 阻絕/Build ID 驗證通過。
  - 100% API Promotion：[#41209428593](https://github.com/tommylin15/janus-omniforge/actions/runs/41209428593) PASS，已切換至正式環境，先前回復版本安全保留。
- **PS-UAT（2026-12-07 依使用者指示暫緩移出 Active TODO；狀態：`DEFERRED_BY_OWNER` / `NOT_VERIFIED`）**：已移入 [Parking Lot](parking-lot.md#ps-uat-deferred-2026-12-07)。前端個人策略頁、S/A/B/C 分類與四時段報告實機生成驗收未執行，不冒充 PASS；既有已上線程式與草稿保存收據保留，待日後使用者明確重啟時再移回。

目前 Active TODO 已無此項待辦；**PS-UAT** 已暫緩移入 [Parking Lot](parking-lot.md#ps-uat-deferred-2026-12-07)（`DEFERRED_BY_OWNER / NOT_VERIFIED`）。PS-VERIFY／PS-DEPLOY 收據如上；完整日線策略訊號、種子未解析規則與 Google 搜尋呈現／型號相容性限制詳 WI，不假稱已驗證。

## P0｜Owner 七檔持股行情與損益｜使用者完整 UAT CLOSED／PASS（2026-10-30）

- [x] **2026-10-30｜使用者確認：七檔持股行情與損益完整驗收完成（Owner UAT PASS）。** 使用者於正式 API-only 100% 發布、非盤中手動刷新 UAT PASS 後，明確回報「七檔持股行情與損益的完整驗收，完成」。本工項按**使用者操作驗收結果**結案，涵蓋七檔持股行情與損益的 Owner 功能驗收，不重新部署、不執行額外輪詢。實際逐檔 quote_at、price_date、previous_close、day-change、aggregate coverage 的原始數字／驗收截圖未附於該回報，因此**不宣稱已另取得七檔逐筆自動讀回或市場資料完整率的機器收據**；原本技術發布的證據仍以 GHCR Actions 與 Cloud Run 收據為準。

- [x] **2026-10-30｜使用者操作驗收：非盤中手動更新 PASS。** 使用者在正式 App 實際操作並回報「非盤中手動更新，操作驗收無誤」。此為使用者提供的正向 UAT 收據，已可結束此操作功能的待驗事項；沒有記錄確切測試時刻、各時段逐一測試或每檔來源價格，故不自行推定盤前、週末、休市日均已逐一實測。既有 Python/Flutter CI、API-only 100% Release 證據獨立保留。**七檔持股行情／損益已於後續使用者完整 UAT 回報中確認完成；本次較早的待驗說明僅作歷史範圍紀錄。**

- **2026-10-30 API-only 正式切流：CLOSED／PASS**：[完整 Release #41018544303](https://github.com/tommylin15/janus-omniforge/actions/runs/41018544303)、[0% Candidate #41022750896](https://github.com/tommylin15/janus-omniforge/actions/runs/41022750896)、[OAuth／Private Boundary #41023923246](https://github.com/tommylin15/janus-omniforge/actions/runs/41023923246) 和 [API-only promotion #41025046594](https://github.com/tommylin15/janus-omniforge/actions/runs/41025046594) 全部 PASS。GHCR `sha256:e8f86fbc258def1e185e3d2f5d10408bdf0c3e924929f4776c793c9b70ae9369`、正式 100% revision `janus-api-00636-lek`、來源 `1bed368a66e8fdcd2eb61e99d1b9b6921edd0ae6`；上一版 `janus-api-00634-nop`／SHA `ea6466738d25a5f86772b34f0366e0b1fd34040f` 保留作可回復基準。原始 artifact 記錄 `phase=PASS_API_ONLY_100_PERCENT`、`lease_released=true`、Jobs／Scheduler／storage／IAM 全部 `mutated=false`；direct promotion 未執行 rollback rehearsal，不能稱回復演練 PASS。**本行為部署時點的待驗記錄；之後使用者已確認七檔行情與損益完整 UAT 完成。逐檔原始數字未另外納入機器收據，不以部署收據取代 UAT。**

- **真實回報**：台灣私有 Proxy 與 Janus API 已部署但 Owner 七檔價格仍未更新；Proxy MIS 200 不是 Owner 實際更新成功。
- **已核對符合新決策（全部非盤中時段）**：`resolve_prices` 現在使用 `phase == regular or force`；使用者手動 POST 可在盤前、盤後、夜間、週末、指定休市日嘗試官方最後可取得的 MIS 報價（含 10 秒硬節流），但非盤中的普通 GET 不自動呼叫 MIS，也不新增高頻 Scheduler。休市沒有新交易時只可呈現最後來源日期與 `stale`／缺值，不能用查詢時間冒充最新成交。新增盤前、夜間、週末、休市日的正負回歸測試。
- **根因二**：Flutter 持股 `refreshQuotes` 原等 9 秒，但 GCP MIS 直連 5 秒後私有台灣代理 12 秒，導致前端先逾時；已限改持股行情請求為 28 秒。
- **根因三**：手動 MIS 失敗備援後，API 可能接著串行執行 TPEx 每段 12 秒官方 EOD，超過 UI 時限。已在 force 路徑跳過同次 TPEx EOD，僅非強制 GET 執行官方 EOD handoff。B ETF 不可假造盤中價。
- **驗證**：追加收盤後手動更新／10 秒節流／14:30 後／TPEx 不串行回歸測試；只記錄來源 HTTP status、成功筆數的安全診斷。[唯讀診斷 #41017222188](https://github.com/tommylin15/janus-omniforge/actions/runs/41017222188) 說明舊 7 筆 HTTPError 均屬原始時段；06:08Z 新 API 切流後沒有相同錯誤訊息，並不代表成功取得報價。
- **結案來源**：完整 Python＋Flutter GHCR Release → 0% candidate → OAuth/private boundary → API-only 100% promotion 已有 Actions/runtime 收據；Owner 七檔行情與損益 UAT 已由使用者於 2026-10-30 確認完成。未附逐檔行情、損益機器讀回或截圖，故僅結案**使用者功能驗收範圍**，不得冒充獨立的逐檔資料稽核報告。

## P0｜Life／Janus 共用台灣出口：安全接線與 Live 驗收｜PARTIAL

- 2026-10-30 使用者一次性核准 Life／Janus 既有 dev 跨專案工程；不得新增獨立代理或付費資源。架構、安全及驗收依 [共用出口 SPEC](spec/shared-taiwan-egress.md)。
- [x] Life 現有 `tw-activity-proxy` 在 `asia-east1`，Live IAM 無公開 Invoker，原 Life VM 可呼叫；Janus API 的 service account 已唯讀確認。
- [x] Life Proxy 限制來源、TLS、GET、禁止任意轉址與過大回應；Life Caller 改走 service identity token，移除源碼內靜態密鑰；源碼及測試已提交 `tommylin15/life_assistant/main`。
- [x] Janus MIS 故障時僅對 HTTP 403/5xx 提供台灣 private proxy 備援；不轉送 429；新增 `tests/test_shared_tw_proxy.py`，選擇性 CI PASS（依各 SHA 的 Actions readback）。
- [x] 歷史代理基線（現已升級至 `tw-activity-proxy-00011-zip`）：Life 共用 Proxy 安全版 [#41010462296](https://github.com/tommylin15/life_assistant/actions/runs/41010462296) 已發布至 `tw-activity-proxy-00006-dep`；私有 IAM、無舊執行環境憑證、MIS 真實 200/rtcode=0000、未授權拒絕及 SSRF 負向皆 PASS。Life 原有觀光署 ZIP 來源仍 `502 ConnectError`，後續候選 [#41011718029](https://github.com/tommylin15/life_assistant/actions/runs/41011718029) 因來源正向不通被阻擋，沒有切流。Life 單一來源整合維持 PARTIAL。
- [x] Janus 完整 Release [#41010601470](https://github.com/tommylin15/janus-omniforge/actions/runs/41010601470)、0% candidate [#41011762417](https://github.com/tommylin15/janus-omniforge/actions/runs/41011762417)、Auth boundary [#41012042952](https://github.com/tommylin15/janus-omniforge/actions/runs/41012042952)、API-only Dev promotion [#41012198081](https://github.com/tommylin15/janus-omniforge/actions/runs/41012198081) 全 PASS。部署後唯讀 [#41012409231](https://github.com/tommylin15/janus-omniforge/actions/runs/41012409231)：100% API revision `janus-api-00634-nop`、build SHA `ea6466738d25a5f86772b34f0366e0b1fd34040f`、MIS flag true、代理仍 private、Life/Janus Invoker 確認。
- [x] Life 官方觀光署來源 TLS **CLOSED／LIVE PASS**：根因嚴格 Python X.509 code 86 缺少 SKI，僅官方 hostname 做精確相容，CA/hostname 保留；[Life 安全發布 #41014398927](https://github.com/tommylin15/life_assistant/actions/runs/41014398927) 與 [正式讀回 #41014672520](https://github.com/tommylin15/life_assistant/actions/runs/41014672520) PASS，100% `tw-activity-proxy-00011-zip`，ZIP HTTP 200／503922 bytes／有效、MIS/私有 IAM PASS。Life VM 排程與匯入另待驗；舊 502／BLOCKED 只是歷史階段。
- [x] **Janus API 切換與 Life 新 Proxy 正式對接：CLOSED／PASS。** [API-only promotion #41012198081](https://github.com/tommylin15/janus-omniforge/actions/runs/41012198081) 已將固定 GHCR source `ea6466738d25a5f86772b34f0366e0b1fd34040f` 切至正式 100%；Life TLS 新版代理上線後 [唯讀驗收 #41015413975](https://github.com/tommylin15/janus-omniforge/actions/runs/41015413975) 確認 Janus `janus-api-00634-nop` 100% Ready、MIS 啟用、Life `tw-activity-proxy-00011-zip` Ready、Janus/Life 指定 IAM、匿名持股 API 拒絕及 public Invoker 0。既有服務地址不變，不需重新部署 Janus 或建立新資源；不取代 Owner 盤中七檔正向驗收。
- [x] **Janus Owner 七檔行情與損益完整操作驗收：使用者 UAT PASS（2026-10-30）**。使用者已確認驗收完成；未提供每檔來源與數字的獨立機器讀回，不假裝已有。Life VM 活動來源定時任務與下游匯入仍屬不同工作線，不因 Janus UAT 結案而被標記 PASS。


## 歷史事件｜持股盤中行情 HTTPError（2026-10-30）｜原故障紀錄；後續 Owner UAT CLOSED／PASS

- **真實異常**：2026-10-30 13:13 Asia/Taipei 使用者持股頁仍顯示 2026-10-29 上市股收盤價格，當日損益全數「待行情」；Owner 已保存價格日期由 Janus MCP 唯讀核對。不能把 UI `checked_at` 誤作行情時間。
- **Dev 證據**：Cloud Run 100% serving revision `janus-api-00627-yox` Ready，`JANUS_MIS_QUOTES_ENABLED=true`；[read-only run #41008292453](https://github.com/tommylin15/janus-omniforge/actions/runs/41008292453) 查到 2026-10-30 UTC 零時之後 7 筆 `quote refresh unavailable: HTTPError`；從 GitHub runner 向相同官方 MIS endpoint 試探取得 HTTP 200、`rtcode=0000`。**不能從 CI 可達推論 Cloud Run 可達**；實際 HTTP status 與原因尚缺，不能判成功修復。
- **已完成局部修正**：Flutter 持股頁將「查詢時間」與真正價格日期分離，顯示來源未啟用／刷新失敗／部分標的未取得今日報價；Flutter 測試與 CI [#41007790393](https://github.com/tommylin15/janus-omniforge/actions/runs/41007790393) PASS。此時尚未在 GCP live 發布該 UI。
- **歷史未追溯的 HTTPError 診斷**：舊版 Cloud Run `HTTPError` 的逐筆 HTTP status（403／429／5xx）仍沒有獨立完整機器證據；此為舊事件資訊缺口，非本次已由使用者確認完成的七檔行情／損益 UAT 的待辦前置。未來如再現實際源站錯誤，另立有界故障排查；不得以不實日期或未核准來源造價、不得繞過 429。
- [x] **Owner 實際功能正向驗收**：使用者 2026-10-30 回報七檔持股行情及損益完整驗收完成，按本人 UAT 確認結案。此項不聲稱逐檔 API 回應、price_date/source/損益數字已獨立保存於技術收據；先前故障及來源日期相關診斷保留歷史紀錄。
- [x] CI／Release、Dev API 100% traffic/image/readback 有固定 Actions 收據；Owner UAT 已由使用者回報完成。**狀態限定**：實際操作結果 PASS，不補造獨立逐檔 raw quote 收據；任何未來新發的官方 MIS 403/429/5xx 應作新事件處理，既有 429 不繞過規則維持。


## 架構優化清單（Architecture Optimizations）

### 第一優先改善項目（P0）：批次調度器死鎖快篩與無效輪詢終止機制 (No-Progress Deadlock Fast-Fail)｜CLOSED／PASS
- **問題背景**：
  - 當 Controller 在等待某項前置條件（例如缺少前置收盤 Core 快照）時，若當前上游無任何正在運行的工作站，該條件在後續 tick 亦絕無可能憑空生成。
  - 舊調度器持續將任務維持在 `pending` 並盲目 `sleep(15)`，直到 `deadline_seconds=3000`（50 分鐘）安全超時，造成時間與容器資源浪費。
- **實作落地成果（Commit: `2b1218fc`）**：
  1. **無前進性停滯即時偵測（Deadlock Fast-Fail）**：在 `jobs/ingestion-core/ingestion_core/batch_controller.py` 加入活躍 Worker 與調度進展監控。若 `has_active_workers == False` 且仍有 `pending` 任務，在連續 2 個 tick（30 秒內）判定為管線停滯，拋出 `RuntimeError("pipeline stalled: pending occurrences cannot make progress")` 快速退場，徹底消除 50 分鐘盲等。
  2. **週末維護快照安全跳過（Safe Skip）**：若缺少當週收盤 Core 快照，將 `iceberg-compaction` 安全標記為 `skipped: missing_weekly_eod_evidence`，不阻塞其他獨立維護。
  3. **受控快照前置判定修復**：允許 `state->>'origin' = 'controlled'` 之受控快照作為維護依賴，避免被退役時間戳防線誤殺。
  4. **CI 回歸驗證 100% 通過**：新增單元測試 `test_chain_fails_fast_on_stalled_pending_occurrences`，通過 GHA CI [Run #40900978444](https://github.com/tommylin15/janus-omniforge/actions/runs/40900978444) 與 [Run #40900978678](https://github.com/tommylin15/janus-omniforge/actions/runs/40900978678)。

## 2026-10-28 待辦收斂決策

第 15～17 項（MCP 本人現金正向讀取、Gemini CLI、Antigravity 首次授權與唯讀工具）已由使用者確認驗收完畢，從待辦移除；收據見 [Operations](spec/operations-and-testing.md)。

SEQ-04「首次新版自然 ingestion→Core→screening 收據」及「新週自然備份收據」依使用者指令直接結案，取消等待，不補造自然執行 PASS。下方舊 SEQ-04 紀錄中的待驗／LIVE_PARTIAL 與下一入口已由本決策取代。

### 已結案：三大批次管線落地（原清單第 12 項）｜CLOSED／PASS

2026-10-29 使用者覆蓋：只以新排程為主，移除舊批次相容／補跑與需求緩衝；部署切換時有界退役啟用點前的操作緩衝，按目前有效持股／關注重建需求，不再要求舊自然收據或30天降格等待。

- [x] 最新`4393543c`四Jobs部署更新及八次canary：[Jobs Rollout #40861786433](https://github.com/tommylin15/janus-omniforge/actions/runs/40861786433) PASS，[設定 #40865007587](https://github.com/tommylin15/janus-omniforge/actions/runs/40865007587) PASS。
- [x] 部署後重跑A真實主鏈：[#40877605031](https://github.com/tommylin15/janus-omniforge/actions/runs/40877605031) PASS；2026-10-28 受控四持久化狀態皆 succeeded。
- [x] B補償／防重複：[#40882231837](https://github.com/tommylin15/janus-omniforge/actions/runs/40882231837) PASS；正向補償、防重複、空佇列全數通過，原始帳本0變更。
- [x] C每日備份：[#40885034131](https://github.com/tommylin15/janus-omniforge/actions/runs/40885034131) PASS；受控`ledger-backup`成功執行並產出終態收據。
- [x] C週末維護與P0優化：Stage清理成功；依賴缺失引發之50分鐘盲等已由P0架構優化（Commit `2b1218fc`）徹底修復並通過CI。
- [x] 正式API切換新版Admin任務清單（`test_admin_batch_dashboard.py`）驗證完成，全文件更新結案。

契約與驗收見 [統一批次 §8.3](spec/unified-batch-flow.md#83-三大管線有界驗收2026-10-28)：部署後三管線各一次真實執行，B含有工作／空佇列，另核對備份隔離還原、排程及防重複／失敗恢復。允許受控觸發相同正式入口，不等週六／新週／多日觀察；通過即結案。19:00為實測目標，不先保證。本項取代上述兩條舊自然收據待辦，不另開自然等待工作；已進入Dev真實驗收，整項維持PARTIAL，允許等待遠端作業至完成。

## 個股頁圖資 v2｜後續擴充（2026-10-28）

本輪整頁重構、四模型呈現與 Dev 發布已由使用者實機確認並有界結案，收據見 [Operations](spec/operations-and-testing.md)。以下只列剩餘功能；規格見[個股頁圖資 v2](ui/stock-detail-charts-v2.md)，不因本次結案自行開工。

- [x] 營收表加「累計 YoY」欄、「近 N 個月新高」橫幅（不得稱歷史新高） — 2026-12-20 上線（`31c71437`；Flutter `final_stock_fundamentals.dart` + `release-flutter` PASS）
- [x] 屬性評分 v1（短線/波段/存股）＋特徵表，批次產出 publication — 2026-12-20 上線（`#50609619567` `mart` 寫入 `40,647` 筆；Live `2330` `69.3/56.0/22.5`、`6488` `87.3/33.1/21.2`）
- [x] 同業本益比（產業 PE 中位數）publication — 2026-12-20 上線（Live `2330` `21.63/19.85, n=170`、`6488` `29.79/19.85, n=170`、`8096` `5.69/8.86, n=31`）
- [x] 技術指標 MACD / RSI — 2026-12-20 上線（MACD(12,26,9) / RSI(6,12)；`release-flutter` 與 `stock_detail_v2_test.dart` PASS）
- [x] 資券圖表、多空因素規則表 v1 — 2026-12-20 上線（Live `2330` 資券借券當沖 4 指標全 `available` 至 `2026-12-18`；`bull_bear_v1` `2330` `+1/6 / -2/4`、`6488` `+1/6 / -4/6`）
- 缺資料（需新 adapter 或授權）：
  - [x] TDCC 股權分散表 adapter（大戶持股、偷偷賣股、籌碼分佈）— 免費、已核准 — 2026-12-20 上線（`#50609619567` `2,007` 檔、`data_date=2026-12-18`；Live `2330` 大戶 `86.81%`。註：「偷偷賣股」需累積 `>= 2` 週快照始自動判定，目前首週為 `insufficient_history`）
  - [x] MOPS 公司基本資料（股本、市值、掛牌年數、經營項目）— 免費 — 2026-12-20 上線（`#50609619567` `2,005` 檔；Live `2330`/`6488`/`8096`/`1259` 驗證 PASS）
  - [x] MOPS 法說會行事曆 — 免費 — 2026-12-20 上線（TWSE/TPEx 第 12 款重訊每日累積，目前 `22` 檔；Live `8096` `2026-12-22 14:00`、`1259` `2026-12-22 14:30` `available`；無近期法說會個股顯示空態並持續每日累積）
  - [x] 財報損益/資產負債欄位（收益比、本業佔比、ROE、ROA）— 2026-12-20 上線（`#50609619567` `1,995` 檔、`0` 警告；Live `2330` `2026Q3` `roe=29.18%`, `debt=29.94%`、`6488` `roe=4.92%`, `debt=51.64%`）
  - [x] 營收 Serving retention 由 24 個月放寬至 ≥ 5 年（年度走勢、2022 起長圖）— 2026-12-20 上線（retention 放寬至 `61` 個月／`1900` 天；Live `2330`/`6488` 達 **`72` 個月** `2020-12-31..2026-11-30`。註：金控 `2882`/`2881` FinMind 回填觸發 `ValueError` 目前維持 `29` 個月；非重點股依 `61` 個月 retention 持續前向累積）

## 全市場歷史資料補齊、KD線、估值河流圖與批次精簡收斂（2026-10-27）

- **全市場基本面 100% 補齊與 Serving 投影 100% PASS（2026-10-27）**：
  - 針對使用者回報「臻鼎（4958）沒有 EPS」進行根本原因定位（先前種子抓取遭遇 Yahoo TW 999 阻擋且未重試）。
  - 開發增量補齊腳本 [`scripts/seed/fill_missing_financials.py`](../scripts/seed/fill_missing_financials.py)，加入 60ms 速率保護與 Yahoo REST 雙重備援端點。
  - 完成全市場 1,238 檔缺失個股補收，種子資料全數回寫：
    - `data/seed/eps_3y.jsonl.gz`：**1,919 檔（100% 全市場覆蓋）**，22,461 筆單季 EPS。
    - `data/seed/revenue_2y.jsonl.gz`：**1,887 檔（98.3% 全市場覆蓋）**，43,953 筆單月營收。
    - 臻鼎-KY（4958）驗收：完整取得 12 季單季 EPS（最新 Q2: 2.19, Q1: 1.33, 2025Q4: 3.22, Q3: 2.46...）與 24 個月單月營收。
  - **Git 提交與 GCP 投影閉環**：
    - 提交 commit `b6c9b540`。
    - GitHub Actions 工作流 `Janus full-market 2Y history seed to dev serving` ([Run #40534367335](https://github.com/tommylin15/janus-omniforge/actions/runs/40534367335)) 執行成功 (`success`，耗時 4m49s)，將全市場 1,919 檔 EPS 與營收同步至 PostgreSQL Serving 快取。
  - **Live Runtime API 線上驗證 100% PASS**（端點 `https://janus-api-2oo7qbkd5q-uc.a.run.app`）：
    - `GET /api/v1/public/stocks/4958/visual-series?metric=eps&limit=8`：回傳 HTTP 200，8 季 EPS 完整呈現。
    - `GET /api/v1/public/stocks/4958/visual-series?metric=revenue&limit=8`：回傳 HTTP 200，8 個月營收完整呈現。
    - 抽檢 2330、3234、8069 均回傳 `status: available`。

- **KD(9,3,3) 隨機指標線與本益比估值河流圖（P/E River Chart）前端實作 100% PASS（2026-10-27）**：
  - **KD(9,3,3) 實作**：
    - 於 [`apps/user_app/lib/final_charts.dart`](../apps/user_app/lib/final_charts.dart) 實作 9 日 RSV 與台灣標準指數平滑（K、D 平滑係數 2/3、1/3）。
    - 繪製 45px 獨立子畫布，標註 80 超買線與 20 超賣線，橘色 K 線與藍色 D 線，即時數值顯示於圖例。
    - 於個股詳情頁提供 `KD(9,3)` FilterChip 開關，支援點擊展開。
  - **本益比估值河流圖實作**：
    - 實作 `FvPeRiverChart`，以滾動近四季累積 EPS（TTM EPS）為基準，動態適配個股歷史本益比區間，繪製 5 條河流倍數線（12x~28x 或高本益比動態階梯）。
    - 4 個半透明色塊區間（便宜 $\rightarrow$ 偏低 $\rightarrow$ 合理 $\rightarrow$ 偏高），墨黑粗線呈現真實收盤價。
    - 支援手勢觸控滑動（Touch / Drag Scrub），即時回顯日期、收盤價、TTM EPS、即時 PE 與估值位階。
    - 個股詳情頁「選擇想看的趨勢」新增「本益比河流圖」ChoiceChip，一鍵自動同步載入 K 線與 12 季 EPS。
  - **回歸測試**：
    - 新增 KD 指標與河流圖 Widget 回歸測試於 [`apps/user_app/test/final_visual_test.dart`](../apps/user_app/test/final_visual_test.dart)。

- **四模型推論與特徵工程因子工廠定位釐清（2026-10-27）**：
  - 確認四個分析師模型（Quant15、Risk12、Fund15、Valuation）之特徵工程已內建於 `intelligence_mart.analyst_inputs`。
  - **無需**使用者額外手動執行因子批次，只要 Core / Serving 歷史資料就緒，Mart 推論啟動時即在記憶體內向量化萃取因子矩陣並直接執行本地輕量 XGBoost 模型推論，零外部 API 費用。

- **專案全部批次盤點與三大精簡管線收斂（2026-10-27）**：
  - 全面盤點專案 11 個排程，找出凌晨人為等待 2 小時（02:30 $\rightarrow$ 04:30 $\rightarrow$ 06:30）與週末 22:30 四重微型批次之過度切割問題。
  - 正式收斂為「**三大精簡管線**」並回寫 [`doc/spec/unified-batch-flow.md`](spec/unified-batch-flow.md)：
    1. **管線 A：交易日收盤一條龍主鏈（平日 18:30）**：行情/財報收取 $\rightarrow$ Core/Serving 投影 $\rightarrow$ 四模型推論 $\rightarrow$ 個人持股估值 $\rightarrow$ 滾動淘汰修剪。
    2. **管線 B：即時記帳與補償管線（每 2 小時）**：有交易才喚醒，佇列為空時 0 秒靜默，零成本。
    3. **管線 C：資料庫備份與週末維護管線**：每日 00:30 備份；週六 22:30 合併執行 Stage/Iceberg/Mart/Core 清理與 PostgreSQL `VACUUM ANALYZE`。

## 全市場 2 年歷史資料補齊與 Serving 快取日常維護（2026-10-27）

- **架構與生命週期契約回寫完成**：已制定並回寫正式契約 [`doc/spec/history-seed-pipeline.md`](spec/history-seed-pipeline.md)，並同步更新 [儲存契約](spec/storage-data-and-ingestion.md) 與 [Retention 治理](spec/retention-governance.md)。
  - **雙層分工**：Core Iceberg (GCS) 為 100% 全市場 $\times$ 完整 2~3 年歷史冷儲存單一事實來源；PostgreSQL `control.*_serving_recent` 為有界低延遲熱快取投影。
  - **GCP Free Tier 守護策略（Cold/Hot Tiering）**：PostgreSQL 絕不無界灌入 300 萬筆日線。實施分級：Tier 1（持股／關注清單／高流動性標的約 150~200 檔）保留 2 年（500日）；Tier 2（全市場其餘 ~1,800 檔）保留 90~120 天近端走勢；低頻單季 EPS（12 季）與單月營收（24 個月）全量進快取（< 10MB）。總筆數受控於 25~38 萬筆，磁碟佔用 < 95MB，安全低於 30GB 限制。
  - **日常全自動滾動淘汰排程**：
    - 每日 18:30 EOD 批次：更新 Tier 1/2 清單、寫入今日行情至 Core Iceberg 與 Serving 快取、自動 Prune 淘汰過期快照（Tier 1 > 750d，Tier 2 > 120d）。
    - 每月 10 日 21:00 營收批次：寫入 Core Iceberg 與 Serving、自動 Prune 淘汰 > 24 個月前營收。
    - 每季財報申報截止日批次：寫入 Core Iceberg 與 Serving、自動 Prune 淘汰 > 12 季前 EPS。
    - 每週六 02:00 DB 維護：清理孤兒快照並執行 `VACUUM ANALYZE` 釋放 dead tuples 與整理 Index。
- **全市場歷史種子全量蒐集與 Serving 投影 100% PASS（2026-10-27）**：
  - 蒐集器實作於 [`scripts/seed/fetch_2y_history_seed.py`](../scripts/seed/fetch_2y_history_seed.py)，採用 10 執行緒多工並行，全量資料壓縮為 `.jsonl.gz`。
  - **全市場 1,925 檔個股全數收錄完成**（耗時 898 秒 / ~15分鐘，無超時無錯誤）：
    - **OHLCV（2 年日頻行情）**：`925,896` 筆，壓縮後僅 14.4 MB。
    - **單季 EPS（3 年單季財報）**：`8,189` 筆，壓縮後 86 KB。
    - **單月營收（2 年月營收）**：`16,250` 筆，壓縮後 166 KB。
  - **PostgreSQL Serving 分級快取投影已全數寫入（Workflow #40522002009 SUCCESS）**：
    - 依據 Cold/Hot Tiering 政策，持股／關注清單（Tier 1）保留 2 年（500日），全市場其餘個股（Tier 2）保留 120 日，單季 EPS（12季）與月營收（24月）全量寫入。
    - 分塊每 2,000 筆獨立 transaction 提交，執行 `ANALYZE` 更新統計資訊，資料庫總體積嚴格受控於 95MB 以內（< 0.3% GCP Free Tier 30GB 限制）。
  - **Live Runtime API 線上驗收 100% PASS**（測試端點 `https://janus-api-2oo7qbkd5q-uc.a.run.app`）：
    - `GET /api/v1/public/stocks/2330/visual-series?metric=close&limit=10`：回傳 HTTP 200，最新收盤價 2400.00。
    - `GET /api/v1/public/stocks/2330/visual-series?metric=eps&limit=8`：回傳 HTTP 200，`data_status: available`，連續 8 季單季 EPS 正確呈現（2026 Q2: 27.25, Q1: 22.08, 2025 Q4: 19.51 ...）。
    - `GET /api/v1/public/stocks/2330/visual-series?metric=revenue&limit=8`：回傳 HTTP 200，`data_status: available`，連續 8 個月單月營收正確呈現。
    - `GET /api/v1/public/stocks/6488/visual-series?metric=close&limit=10`（上櫃櫃買標的環球晶）：回傳 HTTP 200，最新收盤價 814.00。
    - 抽查 `2454`（聯發科，3960.00）、`2317`（鴻海，247.50）、`8069`（元太，157.00）均正常即時回傳。
    - `GET /api/v1/public/kline/2330?limit=200`：回傳 200 筆完整 K 線蠟燭圖資料。
- **全市場補檔任務宣告完成**：全市場上市櫃 1,925 檔股票之走勢圖、K 線圖、單季 EPS 與月營收折線圖已全數連通且有界熱快取投影完畢，可正常運作於日常更新與滾動淘汰機制。

## 個股圖解與白話資訊（2026-10-27 前端增量）

- **程式／測試／部署 100% PASS**：來源 `73f02252c8a7e8c3d2162d7f25dd22a5c023915f`。
  - **前端改進**：四面向圖解（股價走勢、公司營運、價格評價、波動風險）、唯一估值參考價帶、波動比較進度條、公告摘要與閱讀提示、分析與報告技術明細預設收合。
  - **測試驗證**：[Flutter User App CI #40482544858](https://github.com/tommylin15/janus-omniforge/actions/runs/40482544858) SUCCESS，包含 390px 寬度／200% 字級（`TextScaler.linear(2)`）無溢位無例外 Widget 回歸測試。
  - **正式發布與部署**：完整 Release [#40482790589](https://github.com/tommylin15/janus-omniforge/actions/runs/40482790589) SUCCESS；0% Candidate [#40483579702](https://github.com/tommylin15/janus-omniforge/actions/runs/40483579702) SUCCESS；Auth boundary [#40483894328](https://github.com/tommylin15/janus-omniforge/actions/runs/40483894328) SUCCESS；受控 API-only 100% [#40484056048](https://github.com/tommylin15/janus-omniforge/actions/runs/40484056048) SUCCESS。
  - **即時 Runtime 證據**：Cloud Run 正式環境 `https://janus-api-2oo7qbkd5q-uc.a.run.app/app/build-id.txt` 讀回吻合 `73f02252c8a7e8c3d2162d7f25dd22a5c023915f`；`/app/` 回傳 200；保留先前 `ec106165` rollback 基準；不改 Jobs／Scheduler／IAM／Secret／Owner 資料。收據見 [Operations](spec/operations-and-testing.md)。
- **尚待**：由 Owner 實機登入瀏覽個股頁面確認白話與圖解易讀性。

## Owner 關注清單讀取修復／SEQ-08 實機驗收結案（2026-10-27）

- **實機登入驗收完成（2026-10-27 使用者實測 PASS，SEQ-08 結案）**：
  - **關注清單正常載入**：使用者確認「關注」頁面已於 25 秒內正常載入完成，不再顯示「關注清單暫時無法使用」，第二輪 LATERAL index 行情查詢與逾時保護實機驗收 PASS。
  - **普通股進階資料與四模型報告存在**：使用者點入普通股（如 2330 或持股），確認進階資料之四角色模型卡、Fact Pack 週期報告、歷史資料、資料日與版本號已完整連通並有真實資料呈現，實機資料鏈驗收 PASS。
  - **排版混亂與呈現易讀性處理**：使用者確認目前有資料但排版混亂，已明確指定轉入「個股圖解與白話資訊（2026-10-27 前端增量）」獨立進行驗證與部署，不阻礙 SEQ-08 原定模型與報告資料交付。
  - **判定：SEQ-08 核心主線正式宣告結案（CLOSED / BOUNDED_CLOSEOUT_PASS）**。

- **第二輪真實 Root Cause 與部署（2026-10-27）**：使用者於第一次 Dev100 後仍回報「關注清單出不來」，故不能把前次部署標為 Owner 驗收。專用有界 Cloud Run 服務診斷 [#40459679884](https://github.com/tommylin15/janus-omniforge/actions/runs/40459679884) 觀察到 `GET /api/v1/me/watchlist` 有 3 筆 HTTP 200，但 latency 約 10.115／10.475／12.632 秒，明確超出 Flutter 9 秒 timeout；同期間 `psycopg.errors.QueryCanceled` 出現在 watchlist/context DB 讀取呼叫堆疊。修復：將關注清單讀價及共用 EOD quotes 改為依 Owner symbol 的 `publication.stock_serving_recent` 有界 LATERAL 最近筆數查詢，移除每次讀取全市場 `publication.stock_latest` security-barrier DISTINCT ON；Flutter timeout 9→25 秒，超過 10 秒時維持 loading，真正逾時才顯示重試，並新增無全市場 View 的 SQL regression tests。無新 migration、Job 或模型資料異動。
- **第二輪 Release／候選／Auth／API100：PASS**。含同源核准的 Admin Google 共用登入：Release [#40460262500](https://github.com/tommylin15/janus-omniforge/actions/runs/40460262500) Python/Flutter/四映像/registry PASS，source `ec1061652bfb2226e88f1b25aa9d416dee51a2ed`；0%-candidate [#40460824526](https://github.com/tommylin15/janus-omniforge/actions/runs/40460824526) PASS；auth-boundary [#40461139265](https://github.com/tommylin15/janus-omniforge/actions/runs/40461139265) PASS；受控 API-only 100% [#40461306304](https://github.com/tommylin15/janus-omniforge/actions/runs/40461306304) completed/success，來源、回復及 live health/readback gate PASS。Owner 實機登入確認關注清單與四模型資料均 PASS。



- **使用者實機問題**：Janus Dev 關注頁顯示「關注清單暫時無法使用」與錯誤的 `0/50`；獨立已授權 Janus Dev Read-only v2 owner watchlist 仍回傳有效非空資料，不能當成清單已被刪除。截圖不是登入後四模型呈現 PASS。
- **正式 API／Flutter 修補已發布 Dev 100%：PASS（非 Owner 正向）**。程式來源 `ab5b12686839019cec40065fa6d043b6334e52a0`：GET watchlist 先使用既有 PostgreSQL owner rows、cached quotes，行情 refresh 移至 response 後；cached quote reader 失敗時保留已保存列表；Google 同帳號憑證只對 401 唯讀 GET 最多更新重試一次；loading/error 清單數量顯示未知 `—/50` 而非假的 `0/50`。附 Python mock quote 故障及 Flutter 9s timeout/widget regression tests。
- **Gate 真實收據**：完整 Python/Flutter+四映像 GHCR Release [#40452156270](https://github.com/tommylin15/janus-omniforge/actions/runs/40452156270) SUCCESS；0% 候選 [#40452708990](https://github.com/tommylin15/janus-omniforge/actions/runs/40452708990) SUCCESS；auth boundary [#40452973476](https://github.com/tommylin15/janus-omniforge/actions/runs/40452973476) SUCCESS；既有 Dev API-only 100% [#40453071869](https://github.com/tommylin15/janus-omniforge/actions/runs/40453071869) SUCCESS，含 active build-id/health/rollback guard。只改 API/App 路由，未更新四 Jobs／Scheduler／模型／Owner ledger。四 Jobs 先前版本 read-only baseline [#40452493915](https://github.com/tommylin15/janus-omniforge/actions/runs/40452493915) PASS。
- **仍待原定 Owner 已登入畫面正向**：Browser connector 本輪仍需 originating browser context，無法讀取使用者 Android 已登入 session；不能以匿名 401、API-only PASS 或 MCP 資料讀取冒充 Owner UI PASS。需要使用者重整正式 `/app/`，於「關注」或「記帳／筆記→持股」進入普通股，實際檢查進階資料四模型、週期事實報告／歷史、資料日、版本、缺值後才結案 SEQ-08；不重做 TPEx、Core、模型訓練或 Deep Coverage。

## SEQ-08｜TPEx 正式修復及四模型報告/歷史最終讀回（2026-10-27，最新）

- **TPEx 修復、合法新 Core、四 Dev Jobs/API100：PASS**。正式來源 `c4605a84eb46257cbf628b33e2156ebc01f5b9ac`，官方 TPEx price benchmark 9/10月補收與全新 immutable Core `sha256:5d741c0b8804322e87cf7bd4c1a4c04be3244e36e000a216d0fc07912596166a` [#40337663516](https://github.com/tommylin15/janus-omniforge/actions/runs/40337663516)。新版 Release [#40319442822](https://github.com/tommylin15/janus-omniforge/actions/runs/40319442822)、四 Jobs [#40320593857](https://github.com/tommylin15/janus-omniforge/actions/runs/40320593857)、API100 [#40336305146](https://github.com/tommylin15/janus-omniforge/actions/runs/40336305146) 成功，保留五真 UBJ、不重訓、不回落舊模型、不新增資源/IAM。
- **全市場 Quant GCS + PG 真資料：PASS**。本 Core 全市場 Screening `1991`、實際有效 `1820`（TWSE `1058`、TPEx `762`，91.4%）；171 筆合法缺排名。精確 GCS manifest/identity/artifact hash 收據 [#40353770844](https://github.com/tommylin15/janus-omniforge/actions/runs/40353770844)、PG `jsonb_typeof(seq08_quant_rank)='object'` 真 SELECT `1820` [#40354200697](https://github.com/tommylin15/janus-omniforge/actions/runs/40354200697)，相同 immutable Core 且 `PG_SELECT_READBACK_PASS`。公開 2330/2882 兩檔合法 Quant/Risk `ACTIVE_PREDICTED`；未造 10/26 閉市假 EOD。舊 Core 的 TPEx 0/1058 排名不可與本新 Core 混用。
- **Owner 去識別 union Deep Coverage 真實執行及 GCS/PG：PASS**。真正現有 Dev Mart Job [#40355591648](https://github.com/tommylin15/janus-omniforge/actions/runs/40355591648) 成功；GCS hash/identity/feature `READBACK_PASS` [#40356749262](https://github.com/tommylin15/janus-omniforge/actions/runs/40356749262)，Mart execution `2375334c-6cc1-4653-a5b2-d732d9bd8b1e`、目標8檔，Quant `ACTIVE_PREDICTED=6` / `FEATURE_INCOMPATIBLE_OR_MISSING=2`；Risk `6/2`；Fundamental `ACTIVE_CACHED=2` / `FEATURE_INCOMPATIBLE_OR_MISSING=6`；Valuation `ACTIVE_CACHED=4` / `FEATURE_INCOMPATIBLE_OR_MISSING=4`。原始價量／營收／財報缺值按實際原因展示，不拿 fallback 或均值造值。
- **事實報告及 PG 既有分析 history：PASS（存取層未驗）**。[Deep PG readback #40357282484](https://github.com/tommylin15/janus-omniforge/actions/runs/40357282484) `seq08-pg-product-readback` completed/success、`PG_SELECT_READBACK_PASS`，同 execution `private.specialist_product` `8` 列、`four_model_serving` `8`、`analyst_inputs` `8`、`stock_report` `8`，`stock-report.v1` schema `8`，`symbols_with_earlier_history=8`。SQL 全程 READ ONLY、公開回報僅匿名聚合、0 Owner ledger mutation；不能將 PG 保存成功直接宣稱 Owner UI/API 正向驗收。
- **SEQ-08 結案：Owner 已登入個股 UI 正向驗收 PASS（2026-10-27，CLOSED）**。2026-10-27 使用者實機登入確認關注清單正常載入完成；點入普通股（如 2330 或持股）確認四角色卡片、最新 `stock_report`、先前報告歷史、資料版本與缺值標示均有真實資料呈現。UI 呈現排版與易讀性優化明確轉入「個股圖解與白話資訊（2026-10-27 前端增量）」持續執行。**整體 SEQ-08 = `CLOSED / PASS`**。

## SEQ-08｜正式 TPEx→Core→GCS→PG 驗收與 Deep Coverage（2026-10-27 凌晨最新）

- **新 Core 上的真實全市場 Quant 正向已閉環至 PostgreSQL**：固定 model/application source `c4605a84eb46257cbf628b33e2156ebc01f5b9ac`、Core `sha256:5d741c0b8804322e87cf7bd4c1a4c04be3244e36e000a216d0fc07912596166a`，完整 GCS readback [#40353770844](https://github.com/tommylin15/janus-omniforge/actions/runs/40353770844) 精確 execution `fd2a4886-e800-4651-8706-00efed4062cf`、artifact hash readback `RANK_READY_PASS`；接著真正一次 Dev PG read-only SQL [#40354200697](https://github.com/tommylin15/janus-omniforge/actions/runs/40354200697) `seq08-pg-product-readback` completed/success、`PG_SELECT_READBACK_PASS`、`gcp_job_executions=1`。兩者皆確認 `1991` Screening、`1820` 正式 JSONB percentile object、`171` null；GCS 同市場 TWSE `1058`、TPEx `762`，總覆蓋率91.4%，未偽補價格。剩下 `core_stock_21_sessions_incomplete=157`、`market_unresolved=5`、`not_latest_market_core_session=5`、`stock_session_missing_or_stale=4`。
- **公開二股新版真實推論**：PG same-Core 唯讀 spotcheck 顯示 2330 Quant `0.5129968523979187`、Risk `0.28244033455848694`；2882 Quant `0.4791782796382904`、Risk `0.3632313311100006`，四筆 `ACTIVE_PREDICTED`。2330 Valuation PE/PB 亦 `ACTIVE_PREDICTED`；Fundamental 2330/2882 缺 `monthly_revenue_comparison_window_incomplete`，2882 Valuation 缺 MOPS 可比季度，均保持 partial。
- **新 Core Deep Coverage 已觸發，終態未讀回前不稱完成**：[SEQ-08 Deep Coverage #40355591648](https://github.com/tommylin15/janus-omniforge/actions/runs/40355591648) `mart_operation=deep-coverage`、同新 Core、一次現有 Dev intelligence Mart Job + `MART_PRODUCT_PROJECTION=true`，只用既有 Owner 去識別 held/watchlist union、正式五真 UBJ、不 retrain、不 new resources/LLM/Owner ledger。需實際 `seq08-real-mart-acceptance` terminal、GCS `specialist-manifest.json`／`four-model-serving.json`／`analyst-inputs.json`、PG `private.specialist_product` 同 execution 的真資料讀回，與 Fact Pack/歷史/UI 分別驗。
- **Owner UI 尚未驗**：Dev MCP `internal error`；無合法 Owner 已登入 browser session，不能將負向 401 當正向 PASS。SEQ-08 維持 `LIVE_PARTIAL`，PG 上線成功≠四模型全部有值或登入 UI 完成。

## SEQ-08｜新 TPEx Core 真排名驗收（2026-10-27 凌晨最新）

- **TPEx 全市場 Quant 恢復：GCS EXACT PASS**：[新 Core Mart #40339115367](https://github.com/tommylin15/janus-omniforge/actions/runs/40339115367) 原固定 source `c4605a84eb46257cbf628b33e2156ebc01f5b9ac` 真實執行成功；[GCS 精確 readback #40353770844](https://github.com/tommylin15/janus-omniforge/actions/runs/40353770844) 真執行 `seq08-product-readback` SUCCESS、7 offline tests PASS，`status=RANK_READY_PASS`、`scope=EXACT_ONE_NEW_CORE_PG_PROJECTED_SCREENING_GCS_READBACK`、`mart_execution_id=fd2a4886-e800-4651-8706-00efed4062cf`、Cloud Run `janus-intelligence-mart-6g2d4`；new Core `sha256:5d741c0b8804322e87cf7bd4c1a4c04be3244e36e000a216d0fc07912596166a`。Screening **1991**，有效 Quant percentile **1820**（TWSE **1058**、TPEx **762**，覆蓋 91.4%）；另 `core_stock_21_sessions_incomplete=157`、`market_unresolved=5`、`not_latest_market_core_session=5`、`stock_session_missing_or_stale=4`。公開 2330/2882 `rank_valid=true`。GCS artifact `sha256:46b9a692001f7c0e1be52cf1953336acd31ae78f1d863f130e09cdaf09211f07` 與 manifest hash `sha256:664468bc8a8f00e918bda43a1a9c66cd00d50d9fe05f15f7a9f26e1cbdf7c207` 已精確核對，不能混用舊 1058/0 core snapshot。
- **Logging 問題處理**：已實作受限時間／250物件總量／24個近期候選／固定 Core ID／hash 校驗的 GCS 備援驗收路徑（`seq08_product_readback.py`，不擴 IAM）；本次真實 Workflow 已直接成功讀出 exact execution，無需靠備援降低原有驗收 gate。相關離線 tests 隨 [readback #40353770844](https://github.com/tommylin15/janus-omniforge/actions/runs/40353770844) PASS。
- **PG 實際 SELECT 尚待**：已用真 `mart_execution_id=fd2a4886-e800-4651-8706-00efed4062cf`、新 source `c4605a84` 提交既有 Dev 單次唯讀 PG SQL probe [#40354200697](https://github.com/tommylin15/janus-omniforge/actions/runs/40354200697)。只有其完成、`PG_SELECT_READBACK_PASS`、新 snapshot `jsonb_typeof(seq08_quant_rank)='object'` 真數量確定，才能將 PG 正向標 PASS；GCS 投影成功不等於 PG 已驗。
- **仍待 SEQ-08**：PG 讀回 PASS → 以同源新 Core 一次 `deep-coverage` → 讀 `four-model-serving.json`、`analyst-inputs.json`、PG `specialist_product`、Fact Pack／報告及 Owner history → Owner 已登入 UI 正向。Dev MCP `internal error` 且無可用授權 browser session，UI 目前 `NOT_VERIFIED`。無重訓、無新資源、無舊模型 fallback；整體仍 `LIVE_PARTIAL`。

## SEQ-08｜TPEx benchmark Core 補收與新產品驗收（2026-10-26 23:40 台北；最新）

- **Core 有界補收及新 immutable snapshot：LIVE_PASS**。正式 TPEx official price index 2026-09 20 sessions（insert 2/update 17/reuse 1）與2026-10至10/22 15 sessions（insert 15），真既有 Dev ingestion 執行 `janus-ingestion-core-47jlt`：[Core workflow #40337663516](https://github.com/tommylin15/janus-omniforge/actions/runs/40337663516) apply completed/success、`PASS_NEW_OFFICIAL_TPEX_CORE`。**新 Core** `sha256:5d741c0b8804322e87cf7bd4c1a4c04be3244e36e000a216d0fc07912596166a`、core execution `bf26bfb1-3dcc-4f76-85b4-effcc4f25ef3`；舊 Core `sha256:544970f64...` 保持不變。
- **同版修復已部署 Dev**：固定源 `c4605a84eb46257cbf628b33e2156ebc01f5b9ac`。完整 GHCR Release [#40319442822](https://github.com/tommylin15/janus-omniforge/actions/runs/40319442822)、0% API [#40320190614](https://github.com/tommylin15/janus-omniforge/actions/runs/40320190614)、Auth [#40320423764](https://github.com/tommylin15/janus-omniforge/actions/runs/40320423764)、既有四 Dev Jobs [#40320593857](https://github.com/tommylin15/janus-omniforge/actions/runs/40320593857)、API100 [#40336305146](https://github.com/tommylin15/janus-omniforge/actions/runs/40336305146) all completed/success（早期 #40335624533 promotion failure 後受控修復，不算第一次即 PASS）。五份核准真模型權重不變，不採舊模型 fallback。
- **新 Core 上的全市場 Screening／PG 投影 Job 已成功；內容讀回尚未完成**：[SEQ08 new-Core Mart #40339115367](https://github.com/tommylin15/janus-omniforge/actions/runs/40339115367)，`seq08-real-mart-acceptance` completed/success、真 Mart 在新 Core 運行、`MART_PRODUCT_PROJECTION=true`、exit receipt `REAL_JOB_PASS_PRODUCT_CONTENT_READBACK_PENDING`；不等於 PG SELECT／TPEx rank 驗收 PASS。需以同一 execution 的 GCS manifest/artifact 及 PostgreSQL `jsonb_typeof(seq08_quant_rank)='object'` 讀回，按市場呈現 TWSE/TPEx cohort/count；嚴禁將舊 Core 的 1,058 TWSE / 0 TPEx 改稱新版數字。
- **本輪精確讀回 blocked**：已提交精確 GCS artifact readback source/run/Core identity [commit `9dc59f72`](https://github.com/tommylin15/janus-omniforge/commit/9dc59f725be6a058114f770600255bdbab0d853b)，但 [readback #40351124199](https://github.com/tommylin15/janus-omniforge/actions/runs/40351124199) `seq08-product-readback` failed at `CLOUD_LOG_IDENTITY` with `cloud_logging_exact_execution_read_denied`；`gcp_mutations=0`。尚無精確 Mart execution UUID／screening manifest GCS readback，不能聲稱新版 TPEx 排名恢復、PG正式可用或 Fact Pack/Owner history 可用。優先修復既有讀取路徑（可用同權限授權的有界 GCS/PG 唯讀替代證據，不增 IAM 權限或額外付費資源），不可盲目重跑有寫入的 Mart 工作。
- **下一入口唯一 SEQ-08**：解除 GCS/PG 回讀阻塞 → 驗 TPEx 21 sessions/同市場有效排名與 PG 真新 snapshot → 新 Core 上 one-shot Deep Coverage（僅使用現有 Owner 去識別 union）→ 四模型 GCS／PG／報告／Owner history 正向讀回 → 使用者本人授權 session 後 Owner UI 登入驗收。Owner Dev MCP／browser 正向 access 仍不可用，UI = `NOT_VERIFIED`；整體 `LIVE_PARTIAL`，不擅自閉環、不另開 SEQ-09。

## SEQ-08 交易日修正後全市場排名實測（2026-10-26，最新）

- **Quant 真全市場 GCS-only 計算 PASS／未發布 PG**：[真 Mart Job #40300491771](https://github.com/tommylin15/janus-omniforge/actions/runs/40300491771) `seq08-real-mart-acceptance` completed/success、真 Cloud Run `janus-intelligence-mart-p2gc2`、receipt `REAL_JOB_PASS_PRODUCT_CONTENT_READBACK_PENDING`；`MART_PRODUCT_PROJECTION=false`，不改舊 1,991 筆 immutable PG 投影。精確後續 [GCS Artifact readback #40301816784](https://github.com/tommylin15/janus-omniforge/actions/runs/40301816784) `seq08-product-readback` completed/success、**RANK_READY_PASS**，本次新 artifact `sha256:64af70e31e04092de7c90ebe018704a855a581e707ed0eb80cd781c336d2c511` 對應真正 Core `sha256:544970f64e6dd965ca6cf57786a120f3eb39ffeddacd6255bdcc373ade74ffd3`，來源 `43543ac684f34341265069244b5507f51afd5cff`，`analysis_as_of=2026-10-26`、實際最後交易日2026-10-22。
- **真正排名數字**：Screening `1991` 股票；合法同市場 `seq08_quant_rank` percentile **1058**（TWSE 1058、TPEx 0），GCS gate counts：`ranked=1058`、`benchmark_21_sessions_missing=891`、`core_stock_21_sessions_incomplete=32`、`market_unresolved=5`、`stock_session_missing_or_stale=4`、`not_latest_market_core_session=1`，合計 1991。公開 2330／2882 均 `gate=ranked` 且合法 `rank_valid=true`，真 21/21 OHLCV 市場日缺口 0。這是 **53.1% 真實排名覆蓋、TWSE 正向**，絕不等同 TPEx 或全市場完整。
- **部署與 Risk 正向**：[四 Dev Jobs #40281342258](https://github.com/tommylin15/janus-omniforge/actions/runs/40281342258)、[API100 #40299267385](https://github.com/tommylin15/janus-omniforge/actions/runs/40299267385) success；真正 PG/公開兩股唯讀 [#40299434731](https://github.com/tommylin15/janus-omniforge/actions/runs/40299434731) `PG_SELECT_READBACK_PASS`，Risk12 2330 `0.28244033455848694`、2882 `0.3632313311100006` ACTIVE_PREDICTED；Fundamental/Valuation 真缺值照實保留。#40282426306 先前 PG Job `skipped`，不可沿用其綠燈作證；GCS 讀回第一次 #40301481080 只因離線假資料雜湊順序斷言失敗，無 GCP readback，已補測並以 #40301816784 真成功重跑。
- **唯一剩餘工程**：先有界確認 TPEx index price benchmark 為何無法形成 21 個合法同市場 session（891 筆 gate，不能直接當作 891 筆全是 TPEx），缺少資料依既有授權來源小範圍補入真正 Core，不准填造價格／指數；32 筆缺個股窗口按真交易日處理。**GCS-only 成功不等於 PG／Owner 上線**：新合法 Core snapshot 產生後，做完整 `Screening→PG projection→target Deep Coverage→四模型 Fact Pack/Owner report/history` 真讀回，不能覆寫原 `(analysis_as_of,core_snapshot_id,symbol)` 1991 筆 immutable PG。Owner 授權登入 session/MCP 仍不可用，UI 正向 `NOT_VERIFIED`。整體 `SEQ-08=LIVE_PARTIAL`，不重訓／不回退舊模型／不新增 SEQ-09。

## SEQ-08 2026-10-26 晚間真資料進展（最新）

- **同版 Dev Jobs／API100 都 PASS**：正式源 `43543ac684f34341265069244b5507f51afd5cff`。四 Jobs [#40281342258](https://github.com/tommylin15/janus-omniforge/actions/runs/40281342258) `jobs-rollout` PASS、81 tests；API direct 100% [#40299267385](https://github.com/tommylin15/janus-omniforge/actions/runs/40299267385) `promote-api-only` PASS、51 tests，固定 digest/身份讀回；並無舊模型 prediction fallback。
- **修復 PG gate 假陽性並驗真 Core 窗口**：#40282426306 workflow 雖 SUCCESS，但真 PG Job 是 skipped，不能算通過。正確觸發的 [#40299434731](https://github.com/tommylin15/janus-omniforge/actions/runs/40299434731) `seq08-pg-product-readback` 確實執行並取得 `PG_SELECT_READBACK_PASS`。在既有 2026-10-26 immutable Core snapshot `sha256:544970f64e6dd965ca6cf57786a120f3eb39ffeddacd6255bdcc373ade74ffd3`，**2330、2882 均已 21/21 合法市場日、missing 0、`ready_for_same_market_rank`**。真 Risk12 即時唯讀推論：2330 `0.28244033455848694`、2882 `0.3632313311100006` 均 ACTIVE_PREDICTED；Quant 兩檔 X 已足（只缺 `ret20_market_rank`），其餘月營收/2882季財務合法缺值照實保留。
- **舊 PG 排名不可覆寫**：同 snapshot 舊 `private.market_screening_product` 仍 1,991 rows、valid Quant rank 0；屬修正前既有 immutable 投影，不可將 PG SELECT成功冒充新全市場 rank PASS。**GCS-only 真實全市場 Screening** [#40300491771](https://github.com/tommylin15/janus-omniforge/actions/runs/40300491771) 已 executed/completed SUCCESS、Mart Cloud Run `REAL_JOB_PASS_PRODUCT_CONTENT_READBACK_PENDING`，使用相同 Core 但新版本 GCS artifact，強制 `MART_PRODUCT_PROJECTION=false`、零 PG product overwrite／無 LLM／無新資源；實際 `seq08_quant_rank.gate_counts` 仍需從 GCS 內容讀回才可宣稱排名恢復。
- **下一個唯一動作**：[新 GCS-only Screening Artifact 讀回 #40301481080](https://github.com/tommylin15/janus-omniforge/actions/runs/40301481080) 已提交，應核對真 `screening_rows`、`ranked_rows`、同市場 cohort 與 2330/2882 的 rank gate，並完整確認 Job 非 skipped。若 rank 成功，此為 GCS 計算層成功，不等於 PG/Owner正式產品重投影；必須有更新有效 Core snapshot 才能安全發布同版 Screening／target Deep Coverage／報告，不能覆寫舊 composite identity。
- **Owner UI 正向仍 NOT_VERIFIED**：Janus Dev private MCP 依然 internal error，browser session 無法授權讀回；需新登入 session 真測四模型卡、報告、Owner history。整體 `SEQ-08 = LIVE_PARTIAL`，不新增 SEQ-09、不重訓／不重問四模型授權。

## SEQ-08 交易日修正集中部署最新進度（2026-10-26；取代下方進行中快照）

- **四 Job 新版 Rollout PASS**：[GitHub #40281342258](https://github.com/tommylin15/janus-omniforge/actions/runs/40281342258) completed/success，`jobs-rollout` success、81 tests、`ghcr-jobs-rollout-receipt` Artifact 12633431449；發布 immutable model/calendar source `43543ac684f34341265069244b5507f51afd5cff`，沿用五份真權重，沒有 legacy model fallback。
- **API 新版 100% PASS**：[GitHub #40299267385](https://github.com/tommylin15/janus-omniforge/actions/runs/40299267385) `promote-api-only` completed/success，51 tests、`ghcr-api-only-promotion-receipt` Artifact 12639646884；既有 Dev API direct promotion，不變更四 Job/Scheduler/Owner／IAM。
- **先前 #40282426306 為假陽性風險，已正名**：[GitHub #40282426306](https://github.com/tommylin15/janus-omniforge/actions/runs/40282426306) workflow completed/success，但僅 `inventory` job success，`seq08-pg-product-readback` = **skipped**，原因是 request commit message 不符合 `startsWith('ops(seq08): verify exact PostgreSQL product projection')` gate。不能拿其成功取代 Core/PG 正向驗收。
- **新版 Core／PG 真讀回已重新觸發**：[GitHub #40299434731](https://github.com/tommylin15/janus-omniforge/actions/runs/40299434731) 以精確 commit prefix 觸發同一既有 Dev Mart Job 的一次 SELECT＋公開 2330/2882 in-memory feature gate；任務進入 `seq08-pg-product-readback`，結果在最終收據讀回前仍 `PENDING`。現有 immutable 2026-10-26 Core/PG snapshot `sha256:544970f64e6dd965ca6cf57786a120f3eb39ffeddacd6255bdcc373ade74ffd3` 不重寫、不補 10/26 休市日假股價；診斷的 21 sessions 已同步排除休市日與其他市場指數。新同源真模型 ranking/GCS/PG 與 Owner UI 正向仍待實際 readback，不以 PG舊資料成功冒充新版排名。
- **下一關**：核對 #40299434731 的真 Rank input gate；若 Core 仍無新的有效 immutable snapshot，不能覆寫同 `analysis_as_of + core_snapshot_id + symbol` PG 1,991筆舊 Screening；新 Core available 後跑全市場 Screening → Deep Coverage → 四模型 GCS／PG report／Owner history。Janus Dev MCP 仍 internal error 且無可用 Owner browser session，Owner 登入 UI = `NOT_VERIFIED`。整體 `SEQ-08 LIVE_PARTIAL`。

## SEQ-08 休市日校正與 Dev 新版驗收（2026-10-26 下午）

- **已核對技術根因**：既有 Core 2026-10-26 snapshot 的 2330／2882 21 market-session 輸入被 2026-09-25 休市日佔位，10/23 與 10/26 亦為 2026 年已確認閉市日期；參考 `jobs/intelligence-mart/intelligence_mart/market_sessions.py` 與 [舊 Core PG 真資料 #40265638862](https://github.com/tommylin15/janus-omniforge/actions/runs/40265638862)。目前 Core 不應造出 10/26 的不存在 EOD；正確市場日窗口排除閉市日、對同市場選 21 個真 session（20 段報酬），不補價也不偽造排名。
- **新修正 Release／API0／Auth 已 PASS**：正式源 `43543ac684f34341265069244b5507f51afd5cff`，[GHCR full Release #40266792603](https://github.com/tommylin15/janus-omniforge/actions/runs/40266792603)、[四 Job 既有 digest+config baseline #40266979470](https://github.com/tommylin15/janus-omniforge/actions/runs/40266979470)（上一 live source `420b1b5c`）、[0% API candidate #40267268006](https://github.com/tommylin15/janus-omniforge/actions/runs/40267268006)、[OAuth/Owner/Admin/MCP 匿名 boundary #40281196164](https://github.com/tommylin15/janus-omniforge/actions/runs/40281196164) 都 completed/success。五份真 UBJ／Registry 不變，不要求再授權模型或舊模型相容。
- **現階段非結案**：[四 Job 同版 rollout #40281342258](https://github.com/tommylin15/janus-omniforge/actions/runs/40281342258) 已由受控 request 提交，必須讀 `jobs-rollout` 終態及 receipt 的 full canary、source/digest、可回復基準，未有最終成功前不能自行推 API100。[部署後 Mart Core/PG 唯讀 probe #40282426306](https://github.com/tommylin15/janus-omniforge/actions/runs/40282426306) 已在共用 `janus-dev-runtime-writers` queue，僅 SELECT 舊8筆 PG＋在部署版本內記憶體重新計算公共 2330／2882 最新 Core 21 session gate，不寫 PG／GCS 或 Owner。讀回腳本也已套用與模型完全相同的閉市／同市場日期過濾，對應 [selective CI #40282219549](https://github.com/tommylin15/janus-omniforge/actions/runs/40282219549) PASS。
- **下一個唯一入口**：成功四 Jobs receipt → 新 API 0%/Auth same-source gate 下受控 direct 100% → 讀回 PG probe 的新 21 session `gate`／`missing_21_session_count`、舊 immutable PG 0 rank 與正確的「舊版產品」區別；若仍無**新的合法 Core snapshot**，不可覆寫 `(analysis_as_of, core_snapshot_id, symbol)` 舊1,991筆 Screening。新 Core 可用後：新 full-market Quant rank、Owner union Deep Coverage、四模型真實輸出／Fact Pack／報告／history。**Owner 正向已登入 UI 尚 NOT_VERIFIED**（Dev MCP 此前 internal error，不把負向 401 當通過）。SEQ-08 維持 `LIVE_PARTIAL`。

## SEQ-08 新版 Dev 集中發布（2026-10-26 10:42 Asia/Taipei）

- **Release PASS**：本輪 Quant/Risk/財報缺值修正 `f648e1bc` + 完整發布固定來源 `420b1b5cdef91c7df1671660217315f62fc7e77f`；[完整 GHCR Release #40257626504](https://github.com/tommylin15/janus-omniforge/actions/runs/40257626504) Python、Flutter、四元件 publish、anonymous digest verification SUCCESS。沿用四角色五份已核准真 UBJ，沒有重新訓練或舊模型相容。
- **四個既有 Dev Jobs PASS**：[rollback baseline #40257779458](https://github.com/tommylin15/janus-omniforge/actions/runs/40257779458) 現役來源 `462bd1c8`、四 Job pinned digest/config 讀回、GCP writes 0；同版 [API 0% candidate #40258134293](https://github.com/tommylin15/janus-omniforge/actions/runs/40258134293)、[Auth boundary #40258331902](https://github.com/tommylin15/janus-omniforge/actions/runs/40258331902) SUCCESS；[四 Jobs rollout #40258444402](https://github.com/tommylin15/janus-omniforge/actions/runs/40258444402) `jobs-rollout` completed/success、程式 PASS、81 tests pass，正式 receipt artifact `12624496508`。不代表已重跑新的全市場 Screening。
- **API 100% PASS**：[API-only direct promote #40260316596](https://github.com/tommylin15/janus-omniforge/actions/runs/40260316596) completed/success，腳本 `PASS_API_ONLY_100_PERCENT` 僅於新 candidate health/build source SHA、revision traffic/Ready readback 通過時回傳 exit 0；部署同 source `420b1b5c`。保留前版 API revision 僅供系統安全回復，禁止當舊模型 prediction fallback。
- **部署後唯讀真資料讀回 PASS，但新 Quant Rank 仍待 fresh Core**：[SEQ08 PG #40260533885](https://github.com/tommylin15/janus-omniforge/actions/runs/40260533885) completed/success，Cloud Run 既有 Mart Job 唯讀 task `janus-intelligence-mart-7c595`，`PG_SELECT_READBACK_PASS`、`gcp_job_executions=1`、`gcs_persistent_writes=0`、`missing_serving=0`。最新 Core 仍為 **原 2026-10-26 snapshot** `sha256:544970f64e6dd965ca6cf57786a120f3eb39ffeddacd6255bdcc373ade74ffd3`，同舊不可變 PG Screening 1,991 rows、`json_null_rank_count=1991`、`ranked_rows=0`，不是新程式完整重跑後的排名恢復證據；舊產品 8 檔 Quant 0/Risk 2/Fundamental 2/Valuation 4 與 2330/2882 公開探針結果仍為 partial。新版明確回傳 `monthly_revenue_comparison_window_incomplete`、`prior_year_target_base_missing` 等合法缺值理由。**不可覆寫舊 `analysis_as_of+core_snapshot_id+symbol` PG product；必須等待/取得真正不同、完整且可用的 Core snapshot**，再按同版走 full-market Screening → market rank gate_counts/21 sessions → target Deep Coverage → GCS/PG 四模型／報告。市場尚在交易中不以盤中/猜測資料充當官方 EOD。
- **Owner UI 正向仍 NOT_VERIFIED**：Janus Dev private MCP 此輪 `internal error`，無授權的 Owner 登入瀏覽器 session；需真登入讀回持股、觀察股、分析報告、模型卡、Owner history。不能將 401、公開頁或 PG 成功當 Owner 正向驗收。**SEQ-08 = LIVE_PARTIAL，唯一下一入口仍為此完整驗收**。

## SEQ-08 最新模型排名根因與收尾狀態（2026-10-26）

- **最終真資料驗收已讀回**：固定源 `462bd1c85708cb5bc4ce1877d35a3645ff9668d4`；Release #40215268427、四既有 Dev Jobs #40216332296、API100 #40247497520、Screening #40247788673、Deep Coverage #40248399245、GCS five-head #40249008222、PG產品 #40249244086 **PASS**。五真權重/Registry 不變；一次新 Core snapshot `sha256:544970f64e6dd965ca6cf57786a120f3eb39ffeddacd6255bdcc373ade74ffd3`，2026-10-26 8檔 Owner 去識別 union：Quant 0/8、Risk2/8、Fundamental2/8、Valuation4/8，PG `missing_serving=0`。此為部分模型有效，不冒充全角色有效。
- **已證實 Quant 0/8 的直接原因**：[#40251221001](https://github.com/tommylin15/janus-omniforge/actions/runs/40251221001) `PG_SELECT_READBACK_PASS`；本次全市場 Screening **1,991 rows、真正 `jsonb_typeof(seq08_quant_rank)='object'` 為0、JSON `null` 為1,991、最近交易日10/22的1,955 rows**。早先以 `IS NOT NULL` 誤計「1,991有效排名」已更正並由 live 型別讀回反證；這是因子生成前置不成立，不是 PG JOIN 缺漏。2330/2882在 Screen 名單，但排名 `null`。唯一直接工程修正入口：分析 `market_screening.market_features` 中 `accepted_market`、`sessions_21`、完整每股 OHLCV sessions 及 20日報酬基礎的各gate拒絕原因、確認市場日來源後最小修復並重新驗收。禁止將8檔Owner排名偽作同市場全群組，不用Null填假排名，不因全市場有1991股擅自宣稱完整。
- **Risk/財報實際缺口**：Risk 6/8 `latest_market_session_missing_or_stale`、非fixture真Risk12 2/8 ACTIVE_CACHED；Fundamental6/8缺月營收基期及足月窗口；Valuation4/8缺可比財報MOPS季度。公共2330 `log_pe=2.712153434753418`、`log_pb=1.2493306398391724` 真 Valuation PE/PB雙頭預測成功；2882 PE/PB 因4項季財務特徵缺失，正式 missing，不虛構區間。8筆Mart→PG產品資料存在且hash對應。
- **Owner 正向產品驗收**：新版本登入後的持股、觀察股、分析報告、模型卡和Owner history 尚無可用授權 session；Janus Dev read-only MCP 讀取請求 internal error，不能以舊版手機截圖、未登入401或 PG 去識別投影代替 UI PASS。**SEQ-08 = LIVE_PARTIAL，不是 CLOSED**；其餘重點是 Quant X 預處理完整產出、Risk/財報正常缺值處理、Owner 正向產品驗收，沒有額外研究重訓、權重部署或舊模型回復。

## SEQ-08 最終真資料狀態（2026-10-26；本節覆蓋以下舊快照）

- **新版部署 PASS**：fixed app SHA `462bd1c85708cb5bc4ce1877d35a3645ff9668d4`；同版 GHCR Release #40215268427、API 0% #40215944127、OAuth/auth #40216220752、四既有 Jobs #40216332296、Dev API100 #40247497520 全部完成 SUCCESS；五頭核准 UBJ 與既有 ACTIVE GCS 指標保持不變，不需研究重訓或舊模型相容。
- **新真市場／模型工作**：全市場 Screening [#40247788673](https://github.com/tommylin15/janus-omniforge/actions/runs/40247788673)、本輪 deidentified Owner target Deep Coverage [#40248399245](https://github.com/tommylin15/janus-omniforge/actions/runs/40248399245) 各為 Cloud Run 實際 Job success。精確 GCS 產物讀回 [#40249008222](https://github.com/tommylin15/janus-omniforge/actions/runs/40249008222) `READBACK_PASS`：`analysis_as_of=2026-10-26`、Core snapshot `sha256:544970f64e6dd965ca6cf57786a120f3eb39ffeddacd6255bdcc373ade74ffd3`、Mart execution `c2604239-f954-4819-bfc2-6e102d62fcaf`，8檔，Quant 0/8（全部缺 `ret20_market_rank`）；Risk 2/8（ACTIVE_CACHED）、Fundamental 2/8、Valuation 4/8；剩餘嚴守缺值。Rank/價量完整窗口仍為可觀測 concrete BLOCKER，非重訓要求。
- **PostgreSQL 真投影 PASS**：[ #40249244086](https://github.com/tommylin15/janus-omniforge/actions/runs/40249244086) `PG_SELECT_READBACK_PASS`，同 Mart execution 8 rows，`missing_serving=0`，Quant／Risk／Fundamental／Valuation 各角色分布完全等於 GCS。新版 2330 Core 公共獨立真 Valuation PE/PB `ACTIVE_PREDICTED`，回傳 `log_pe=2.712153434753418`、`log_pb=1.2493306398391724`；其 Quant／Risk／Fundamental 仍缺特徵。2882 Valuation 缺合格可比較 MOPS 季財務，其他3模型也缺特徵。兩股皆**不在**本輪8檔 Owner target union；`public_samples_present.2330=true / 2882=false` 是 PG 歷史存在性，不代表本輪8檔新品報告已交付。
- **量化排名接線待釐清**：新版市場 rank 對這2股讀回0個，八檔 Quant 皆無合法 rank。已做第二輪小範圍只讀 full-market cohort aggregate [#40249995006](https://github.com/tommylin15/janus-omniforge/actions/runs/40249995006)，其結果依 Workflow/收據追加，不應將執行中當PASS。第一次診斷 #40249709135 為新 SQL 區塊 IndentationError，僅離線測試 FAIL、未派送雲端 Job；程式已修正。
- **未完成且必須留在 SEQ-08**：Quant 0/8 的 full-market rank／Core screening coverage、Risk 6/8 missing latest valid session、Fundamental 6/8 少月營收／基期、Valuation 4/8 少MOPS 可比季。Owner **新版**正向登入、個股報告卡、分析歷史及 UI 沒有可用授權 session（Janus MCP read-only 回 internal error），維持 `NOT_VERIFIED`。不保留舊模型 fallback；不將部分真推論/PG readback宣稱四模型全數完成，SEQ-08 = **LIVE_PARTIAL**。

## SEQ-08 2026-10-26 現役修正版部署／真資料入口（覆蓋下列歷史快照）

- **已部署最新模型 serving 程式**：source SHA `462bd1c85708cb5bc4ce1877d35a3645ff9668d4`；四模型五份核准真UBJ **未重訓/未換權重**，GCS atomic ACTIVE `models/registry/seq08-four-models-active.json` 沿前輪 #40193843435。非交易日 Quant/Risk 特徵與同市場 Screening rank 已修正且 CI PASS。
- **完整 Release** [#40215268427](https://github.com/tommylin15/janus-omniforge/actions/runs/40215268427)、四 Job 舊image基線 [#40215440753](https://github.com/tommylin15/janus-omniforge/actions/runs/40215440753)、Dev API 0% candidate [#40215944127](https://github.com/tommylin15/janus-omniforge/actions/runs/40215944127)、Auth 負向邊界 [#40216220752](https://github.com/tommylin15/janus-omniforge/actions/runs/40216220752)、**四既有 Dev Jobs rollout** [#40216332296](https://github.com/tommylin15/janus-omniforge/actions/runs/40216332296)、**新版 API 100%** [#40247497520](https://github.com/tommylin15/janus-omniforge/actions/runs/40247497520)：以上 Workflow 各自 completed/success；Jobs `phase=PASS`、API `promote-api-only=success`。不新增雲端資源、排程、模型相容或回復責任。
- **新版 Live 尚待**：全市場 Screening 真工作 [#40247788673](https://github.com/tommylin15/janus-omniforge/actions/runs/40247788673) 已派送進既有受控 Dev 工作流程，**目前 in_progress，不宣稱模型真預測 PASS**。下一步按結果再做最新合法 Core snapshot 的一次 `deep-coverage`，讀回 `four-model-serving.json`、Quant/Risk coverage、PG `private.specialist_product` 及獨立 2330／2882 公共股票驗收。
- **Owner 個人資料／UI**：先前五張畫面只證明舊版曾可登入；此新版正式登入 Owner 報告／歷史／UI 尚未取得可授權正向 session。Janus 唯讀 MCP 直接讀 2330、2882 和 Owner 都遇內部錯誤，不能標 PASS；不得造值或洩露私人組合。整體 SEQ-08 = **LIVE_PARTIAL**，不提前 CLOSED。

## SEQ-08 最新實際部署快照（2026-10-25；覆蓋本檔以下較早的「未部署」描述）

- **五真權重**：現有 Dev GCS create-only SHA readback [#40182200560](https://github.com/tommylin15/janus-omniforge/actions/runs/40182200560) PASS；Quant15、Risk12、Fundamental15、Valuation PE/PB 五頭原生驗證。
- **同版發布**：目標 application source `a2881c5c2532beb5570e29a1fda4472c7bb0d448`；完整 Release [#40184318031](https://github.com/tommylin15/janus-omniforge/actions/runs/40184318031) PASS；API 0% [#40184723596](https://github.com/tommylin15/janus-omniforge/actions/runs/40184723596) PASS、Auth [#40184856961](https://github.com/tommylin15/janus-omniforge/actions/runs/40184856961) PASS；四 Dev Jobs [#40184957380](https://github.com/tommylin15/janus-omniforge/actions/runs/40184957380) `phase=PASS`；API 100% [#40192646498](https://github.com/tommylin15/janus-omniforge/actions/runs/40192646498) `PASS_API_ONLY_100_PERCENT`（底層故障安全回復不是舊模型相容要求）。
- **五頭新 Registry 正式 ACTIVE**：read-only [#40193222840](https://github.com/tommylin15/janus-omniforge/actions/runs/40193222840) 當時證實舊模式/新指標缺失；受控 create-only [#40193843435](https://github.com/tommylin15/janus-omniforge/actions/runs/40193843435) `CREATE_ONLY_ACTIVE_SHA_READBACK_PASS`，5/5 模型再次驗 SHA 與特徵，唯一 `models/registry/seq08-four-models-active.json`，未覆寫舊 Registry／Owner／PG。
- **非fixture 真推論**：首輪 #40194391101 preflight FAIL（唯讀 #40194848340 確認沒有派送）；第二輪既有 Mart 真實 Job [#40195093746](https://github.com/tommylin15/janus-omniforge/actions/runs/40195093746) `REAL_JOB_PASS_PRODUCT_CONTENT_READBACK_PENDING`、Core 真快照成功。
- **2026-10-25 最新產品唯讀驗收**：[ #40202862020](https://github.com/tommylin15/janus-omniforge/actions/runs/40202862020) `READBACK_PASS`、8 檔非fixture：Quant 0/8、Risk 0/8、Fundamental 2/8、Valuation PE+PB 4/8；2330／2882 **不在**本輪私有 held/watchlist 目標聯集；Owner 登入與 `private.specialist_product` SQL 正向讀回仍 `NOT_VERIFIED`。GCS 五頭新 Registry SHA 再驗 PASS，不等於四角色已有可用預測。
- **已定位資料日期根因**：唯讀 [#40203590101](https://github.com/tommylin15/janus-omniforge/actions/runs/40203590101) 成功，`analysis_as_of=2026-10-25`、8 檔 `latest_trade_date=2026-10-22`；Risk 8/8 `no_current_trade_observation`、Quant 同因+8/8 `full_market_same_day_percent_rank_missing`。Fundamental 6/8 缺月份／同期基期、Valuation 4/8 缺可比 MOPS 四季財報，是真實資料缺口、不可偽補。
- **已提交非交易日修正，** `analyst_inputs.py` 與 `market_screening.py` + `tests/test_seq08_market_sessions.py`：只用最後合格市場交易日、最多7曆日且股票與市場日一致；Quant全市場同日期至少100股排名（不從Owner八檔自行排名），缺值保持partial。該修正 main SHA `be4c8073af289029cf1a65846b68df8244930eb1`，**尚未重新 Release／Dev deployment；現役 runtime 仍是原 `a2881c5c`**。離線 CI #40204115769 PASS；完整產品／PG CI [#40204115801](https://github.com/tommylin15/janus-omniforge/actions/runs/40204115801) 查結果後再更新。
- **唯一下一入口仍是 SEQ-08 Live 收尾**：確認上述修正 CI → 同版 Release/四既有 Dev Jobs/API 安全部署 → 以新的合法 Core/Screening snapshot 重跑一次有界 8股/報告；讀回 Risk/Quant 的新特徵與 Cohort 順序（不修改已有不可變2026-10-25 screening PG），Fundamental/Valuation 缺值逐項展示；另外以正式 public Core 路徑驗 2330／2882，Owner 正向 UI/PG 需可用授權登入 session。未得到即 `LIVE_PARTIAL`，不再問四模型人工發布授權、不使用舊模型補值。

更新：2026-10-25（Asia/Taipei）。SEQ-01～03 DOC／CODE／OFFLINE_PASS；SEQ-04既有Dev四Job/API、migration069、PG隔離還原、單一兩小時Scheduler部署與14:30自然Controller tick PASS。Stage48h #40172644132 實刪223件／42,540,741 bytes（#40173298619後驗到期候選0），Private retention #40173273728 刪daily1份／26,044,882 bytes且PG成功，Iceberg現役catalog76／76通過。**2026-10-19當週 weekly 副本已補建成功**：#40175398373 新建1份30,872,328 bytes與原daily SHA-256一致；同run將舊10/25 00:30 backup occurrence從running修復為succeeded，CAS 1筆、outbox 1筆、讀回PASS。Owner／Admin真人登入後UI已由使用者提供2026-10-25手機瀏覽器五張截圖正向驗收PASS（Owner今日／持股／個股私人資料，Admin自動工作及六桶GCS盤點）；不保存個資截圖或token、不把畫面當作OAuth audience／A/B server isolation API驗收。**剩餘正式自然時點**為10/26新版02:30 ingestion→Core→screening與10/26新週首次自然備份驗收。SEQ-04=BOUNDED_CLOSEOUT_PASS／OVERALL_LIVE_PARTIAL；原定未到期自然時點不冒稱成功、不另設長期觀察。

**SEQ-08 最新發布決策（2026-10-25）**：使用者再次指定直接套新版四模型；不保留舊模型相容、舊模型回復與重複人工發布授權。這不是 live 切換收據；截至最近可驗證讀回 #40177858431，Risk 仍 DETERMINISTIC、另三份 ACTIVE pointer 缺失。原有 SEQ-05～07 程式離線 PASS 可沿用，新版五權重正式導入與 feature parity 後始能集中發布。模型候選唯讀／create-only 準備入口新增 `scripts/gcp/seq08_candidate_import.py`；不以工具存在當作 GCS 匯入。

## 唯一順序線

依序 **SEQ-01 → 02 → 03 → 04 → 05 → 06 → 07 → 08**。不再分線派工；舊 UB／RV／D07／D08 是對照ID，不是另一份佇列。
每項固定拆為文件設計、程式開發、測試驗收、部署，完整指示見 [AI逐項指令](execution-cards/sequential-delivery.md)。

| 順序／任務 | 整併舊項 | 目前基線 | 部署歸屬 | AI 指示 |
|---|---|---|---|---|
| SEQ-01 收取、清理與市場分析總控 | UB-01 | DOC／CODE／完整離線217 PASS／Flutter7 PASS；live與部署交SEQ-04 | SEQ-04 | [四階段指示](execution-cards/sequential-delivery.md#seq-01) |
| SEQ-02 持股、買賣與觀察設定快照 | UB-03、4J／4R 的本次增量 | DOC／CODE／OFFLINE_PASS（220 Python、270 API、Flutter User PASS）；live/部署交 SEQ-04 | SEQ-04 | [四階段指示](execution-cards/sequential-delivery.md#seq-02) |
| SEQ-03 日週月備份、保留清理與回復範圍 | UB-04（不是重開 OPS-P0-1） | DOC／CODE／OFFLINE_PASS（234 Python；API270、Mart247、Ingestion209）／LIVE與DEPLOY交SEQ-04 | SEQ-04 | [四階段指示](execution-cards/sequential-delivery.md#seq-03) |
| SEQ-04 基礎批次集中部署與兩小時切換 | UB-05：UB-01／03／04 合流 | 已有部署、清理、Controller、weekly 補建及 Owner/Admin UI 收據保留；2026-10-28 使用者取消兩條自然收據等待，行政結案，非新增 runtime PASS | 後續改走上方三大批次管線落地 | [歷史四階段指示](execution-cards/sequential-delivery.md#seq-04) |
| SEQ-05 Valuation 真資料、唯一估值卡契約 | RV-01…06、UB-02 Valuation 子功能 | **LIVE_CORE_ONEOFF_PASS／DOC_CODE_COMMITTED／OFFLINE_PASS／MART_API_LIVE_PENDING／DEPLOY_SEQ-08**：#40172093172真正透過既有Dev Job完成FinMind 2882 PB 2025-10至2026-08共11月11筆、Yahoo 2026Q2 BVPS=69.37 1筆，Stage→Core讀回11/11月、獨立#40172603358讀回兩股24/24有效月及BVPS=69.37，0來源失敗。2330既有FinMind四季EPS直接相加=86.28元，Mart程式標記research approximation。#40172051959分析測試226 passed，FinMind/Yahoo均標為approved_fallback。一次性工作已封存，#40172457154重觸發安全跳過0 mutation；Mart/Fact Pack/API最新版程式未部署，未有新版live報告價帶 | 唯一下一工程入口SEQ-06四模型正式serving、版本及共用快取；其後SEQ-07報告／Owner history／UI接線；最後SEQ-08集中部署Mart／Fact Pack／API／前端及認證讀回。SEQ-05部署仍交SEQ-08；不得重收11個月或重派一次性請求 | [四階段指示](execution-cards/sequential-delivery.md#seq-05) |
| SEQ-06 四模型正式上線模式、版本與共用快取 | UB-02、D07 serving、Risk API/UI、D07-CROSS-JOB-MODEL-CACHE；必要 parity | **ORIGINAL OFFLINE_PASS；2026-10-25 USER_PUBLICATION_APPROVED_FOR_ALL_FOUR；REAL_MODEL_BYTES_LOCAL_RELOAD_PASS；LIVE_REGISTRY_NOT_ACTIVE**：原 serving/快取 #40174399997／#40174400071 PASS；新增 [v26 Core MOPS 五因子 mapping d15e4d70](https://github.com/tommylin15/janus-omniforge/commit/d15e4d70af9d0238822918698be3f0ea9efaa8f6)（已用 source XBRL TWD 及同季 YTD revenue YoY、缺值 fail closed），[CI #40177556379](https://github.com/tommylin15/janus-omniforge/actions/runs/40177556379) SUCCESS。讀取真實 Drive 權重並重載 Quant XGB15、Risk XGB12、Fundamental RC1 XGB15、Valuation v26 PE/PB XGB5；Quant／Val雙頭固定向量誤差0，封包僅本地產生，**未上傳GCS**。GCS [唯讀 #40177858431](https://github.com/tommylin15/janus-omniforge/actions/runs/40177858431)：Risk registry mode=DETERMINISTIC、Quant／Fundamental／Valuation三份 active pointer 不存在；新技術門檻：Risk12 四新增因子服務接線／替換舊8 pin、Quant15 特徵供應與版本、Fundamental15＋5% X-only abstention、Valuation PE/PB 雙頭與 Core 真實日期／單位 parity。批准不是已 ACTIVE，原 Research 封包限制仍保存歷史語意 | **併入 SEQ-08 正式發版前完成 GCS candidate create-only import／hash、四模型 feature parity與必要 serving 修改、Registry／PG／Owner UI 驗收；若必要源資料缺失明列 partial** | [四階段指示](execution-cards/sequential-delivery.md#seq-06) |
| SEQ-07 分析報告、Owner history 與 UI 完整接線 | UB-02、D08、RV-05 合流 | **DOC／CODE COMMITTED／OFFLINE_PASS／DEPLOY_DEFERRED_TO_SEQ-08**：程式 SHA [f9ace32b](https://github.com/tommylin15/janus-omniforge/commit/f9ace32b795e6c1895901e7750f18be2f57da575)。Fact Pack週期報告保存四ML serving版本／狀態與缺值，model／input變更控制重產；Owner專屬持股／觀察股歷史唯讀API有auth／hash／去重；Flutter呈現四角色資料日／版本／缺口、唯一估值區間、報告沿用與歷史，CEO按需及Gateway故障退回事實報告。Python API／契約 #40175446096 275 passed／7 skipped／2 warnings，最新 #40175926343 272 passed／7 skipped／2 warnings；Flutter #40175926335 SUCCESS（widget tests＋PWA build）。真四artifact GCS／Valuation accounting／登入後正向Owner與Gateway live未驗；不宣稱四ML已 ACTIVE | **唯一下一工程入口 SEQ-08：固定SHA/digest 集中部署 Mart／API／Flutter、Owner登入／四模型／2330／2882真資料與rollback驗收** | [四階段指示](execution-cards/sequential-delivery.md#seq-07) |
| SEQ-08 四分析師到報告 UI 集中發布驗收 | UB-02 完成 gate、RV-06、D08 發布 | **CLOSED／LIVE_PASS**：TPEx 官方修復與新 Core #40337663516 PASS；全市場 Quant 1,820 檔（91.4%）與 PG 投影 #40354200697 PASS；Owner 去識別 8 檔 Deep Coverage（GCS/PG）#40357282484 PASS；第二輪 Watchlist LATERAL index 行情查詢與 Flutter 逾時修復部署 Dev100% #40461306304 PASS；2026-10-27 使用者實機登入確認關注清單正常載入、個股進階四模型卡/Fact Pack/歷史/版本號真實資料呈現 PASS。 | 核心工作已結案（排版易讀性轉入 2026-10-27 前端增量） | [四階段指示](execution-cards/sequential-delivery.md#seq-08) |

### SEQ-04 時段變更決策（2026-10-25；Cloud Scheduler 已切換，live部分待驗）

使用者指定：台北時間每日00:30 PG備份、每日02:30 ingestion、週一至五04:30 market-screening、週一至五06:30 private，Stage每日22:30／週六Iceberg22:30／mobile-ledger依既有條件。**程式契約已部署、原有Cloud Scheduler切換已完成**：唯一入口 `janus-ingestion-daily` 實際 `30 */2 * * *`／Asia/Taipei／ENABLED，HTTP target／OAuth身分未變，沒有新增第二Scheduler；部署與獨立GCP讀回 #40163729460／#40163927739 PASS。此時段設定成功不等於第一次新cron自然觸發成功，後者及批次資料鏈／Stage／Owner／UI仍需有界驗收。

## 階段狀態與接手規則

- SEQ-01 已依使用者授權開工；本輪修正來源失敗與 Mart queue 狀態，並使舊測試遵守現行 EOD／target-only 契約，未重建 Controller／Scheduler。已取得完整離線腳本及 Flutter Admin targeted 的同版 CI SUCCESS 收據；離線階段可交接SEQ-02，待SEQ-04執行集中部署與live。
- 本次文件整理完成，不等於每個任務的設計已審定或工程完成。上表基線來自 main 已提交程式／既有文件收據，沒有新的runtime驗收。
- 每次只執行使用者指定任務／階段；未指定階段時按該任務四階段指示完成可做範圍。遇跨任務集中部署，將部署及live驗收記為 `DEFERRED_TO_SEQ-04/08`，不是PASS；其餘前置交付完成即可往下一順序準備，不造成循環等待。
- SEQ-04結清SEQ-01…04；SEQ-08結清SEQ-05…08。測試驗收分部署前離線／Release與部署後真實驗收，不能在未部署時假稱live PASS。
- 記錄格式：`任務｜文件設計狀態｜程式狀態｜測試狀態（offline/live）｜部署狀態｜SHA/證據｜下一階段`。只在此維護active狀態；Operations保存收據。

### SEQ-05 四階段紀錄（2026-10-25，第四輪：一次性第三方補資料）

`SEQ-05｜DOC=UPDATED／CODE=Core補資料/簡化EPS及Mart→Fact Pack→API COMMITTED／OFFLINE=PASS（[分析CI #40172724791](https://github.com/tommylin15/janus-omniforge/actions/runs/40172724791) 227 passed／1 warning）／LIVE_CORE=PASS（[有界一筆Job #40172093172](https://github.com/tommylin15/janus-omniforge/actions/runs/40172093172)，FinMind PB 11筆、Yahoo BVPS 1筆，Core月份11/11讀回、source_errors=[]）／MART_AND_API_LIVE=NOT_DEPLOYED／DEPLOY=DEFERRED_TO_SEQ-08／唯一下一入口=SEQ-06（四模型正式serving、版本／共用快取、train-serving一致性）→SEQ-07（報告／Owner history／UI完整接線）→SEQ-08（含Valuation Mart/Fact Pack/API在內的集中部署、2330／2882真實登入讀回）。SEQ-05的部署責任交SEQ-08，並非下一個序號直接跳SEQ-08。`

使用者要求「補資料不用太嚴謹，直接做加總」：2330以既有FinMind Core 2025Q3 17.44 + 2025Q4 19.51 + 2026Q1 22.08 + 2026Q2 27.25 = **86.28 TWD/share**，只作`last_four_reported_quarters_simple_sum`研究參考，不宣稱配股調整後、稀釋EPS或法定四季合計。這四筆原本已在Core，沒有重新寫入。2882 Yahoo來源（`https://tw.stock.yahoo.com/quote/2882.TW/profile`）公開2026Q2 BVPS=69.37 元，已隨來源原始回應透過 Stage 入 Core；FinMind `TaiwanStockPER` 2025-10至2026-08 11個月PB最後交易日共11筆已實際入 Core。實際source ID為`finmind`和`yahoo-finance`、角色為核准fallback，不冒充官方來源。Core估值snapshot=3874132956674698219、財務snapshot=6504132269236397893。唯一Dev Job execution `janus-ingestion-core-lwwg5`，GCP範本未變、未增費服務與Scheduler、Owner資料未異動。正常既有Stage 48h清理政策不變。

封存 `ops/seq05-oneoff-quickfill.json` 為 `approved=false/closed_after_success=true`，再由[Noop #40172457154](https://github.com/tommylin15/janus-omniforge/actions/runs/40172457154)讀回 `SKIPPED_ALREADY_COMPLETED/data_mutations=0`。禁止將此一次性工作設為常態排程，或再次重派。獨立二次Dev Core唯讀 [#40172603358](https://github.com/tommylin15/janus-omniforge/actions/runs/40172603358) 終態SUCCESS：2330有效月24、2882有效月24、2882 BVPS=69.37(TWD_per_share)與source=yahoo-finance實際讀回，Core雙表snapshots分別3874132956674698219／6504132269236397893。不是Mart正式發布驗收。

**完成範圍**：兩股估值所需原始資料已具備研究路徑；**未完成**：新的Mart materialization、Fact Pack寫入、API正向登入及前台顯示未部署或驗收，仍依SEQ-08；不能把已進Core直接當成已進Mart。下個工程入口先完成SEQ-06四模型正式serving與離線契約，再完成SEQ-07報告／Owner history／UI；其後在SEQ-08受控部署Mart+API及兩股真實讀回。SEQ-05不再研究補抓來源。詳見[Valuation SPEC](spec/valuation-range.md)。

### SEQ-04 有界實刪新收據（2026-10-25）

- **Stage 48h = LIVE_APPLY_PASS**：[#40172644132](https://github.com/tommylin15/janus-omniforge/actions/runs/40172644132)，原有`janus-ingestion-core` Job execution `janus-ingestion-core-9dd52`。實際 `604 → 381` 件，`73,943,009 → 31,402,268 bytes`，計畫／實刪均223件／42,540,741 bytes，generation-fenced worker與獨立GCS清冊讀回吻合；非dry-run或推算。此次僅Dev Stage，無Core/Mart/Private刪除。
- **首次Private執行失敗已保留歷史、後續修復PASS**：同#40172644132 Private VM回傳exit1，未獲該run清理成功；後續以 #40173273728 單獨重跑Private，實刪daily1份／26,044,882 bytes，daily8→7並讀回10/25 PG retention_status=succeeded。沒有重跑Stage。PG current catalog 76／76通過，Owner/Admin與10/26自然資料鏈仍待驗。
- **本輪已到期有界清理／catalog CLOSEOUT=PASS**：Stage、Private、current pointer與自然Controller tick均有真實收據；整體SEQ-04仍保留下一個02:30收取與週副本、Owner/Admin AUTH_REQUIRED、舊備份occurrence作個別驗收，不列FULL_PASS。詳見[Operations](spec/operations-and-testing.md)。

### SEQ-04 weekly與舊00:30 occurrence 即時修復收據（2026-10-25）

- [#40175398373](https://github.com/tommylin15/janus-omniforge/actions/runs/40175398373) workflow SUCCESS；有界12 tests PASS；由已成功2026-10-19 daily 備份原始generation與PG checksum驗證，原始內容不覆寫，以目標`ifGenerationMatch=0`新建`weekly/2026-10-19.dump` 1件／30,872,328 bytes並下載SHA-256讀回PASS。2026-10-26下一週不能預先建立，保留該週自然首次成功驗收。
- 同run精確將`ledger-backup/2026-10-25/00`在PG backup+retention均succeeded且日期／state匹配的條件下CAS `running→succeeded`、outbox 1筆，PG讀回PASS；不將不同的02:30 occurrence冒充00:30。初次 #40175288842 因pytest缺失中止、實際寫入0，第二次修復PASS。
- **已完成的這兩項從SEQ-04 active blocker移除。** 不建立新Scheduler／Job、不重新備份、無Owner資料變更；本輪只保留10/26自然時點與Owner/Admin授權UI正向驗收。詳細來源以 [Operations](spec/operations-and-testing.md) 為準。

### SEQ-04 Owner／Admin 手機登入後畫面實測（2026-10-25；UI_PASS）

- 使用者在同一對話提供5張手機Dev瀏覽器截圖：Owner登入後「今日」與資產摘要、私人持股損益／個股持倉／公開事實卡正常呈現；Admin登入後能讀營運自動工作狀態與GCS六桶盤點真實結果。**Owner與Admin真人UI正向PASS，不再標記AUTH_REQUIRED，無須再次登入。**不將畫面誤當OAuth token/audience、跨Owner或session API完整正向證據；未執行的API項目維持NOT_DIRECTLY_VERIFIED，但2026-10-12既定規則不要求每次真人A→B→A，沿用自動auth邊界測試。
- 不把使用者電子郵件、投資組合細節、金額或截圖存入GitHub。截圖中的上市／上櫃部分資料缺漏及「持股報價暫時無法更新」是**資料／報價**提示，不作登入失敗判斷；若下次自然批次仍重現，再依SEQ-04/SEQ-08功能範圍分析。SEQ-07新版分析／歷史UI仍待SEQ-08實際部署後驗。
- 限定範圍的最新證據見[Operations](spec/operations-and-testing.md)。SEQ-04整體仍保留10/26首次新版自然資料鏈與新週備份收據，不把截圖推論為全系統LIVE_PASS。

### SEQ-04 四階段紀錄（2026-10-25，進行中）

`SEQ-04｜DOC=UPDATED／CODE=COMMITTED／DEPLOY=PASS（#40163729460、#40163927739）／NATURAL_CONTROLLER=PASS（#40170098722）／STAGE_48H_APPLY=PASS（#40172644132，後驗#40173298619）／PRIVATE_RETENTION_APPLY=PASS（#40173273728）／ICEBERG_CURRENT_CATALOG=PASS（76/76）／WEEKLY_BACKFILL_2026_10_19=PASS（#40175398373，30,872,328 bytes SHA-256 verified）／OLD_LEDGER_BACKUP_0030_CAS=PASS（#40175398373，1列狀態CAS與1筆outbox）／OWNER_ADMIN_UI_AUTH=PASS_USER_SCREENSHOTS_2026_10_25（非API或雙Owner隔離驗收）／OVERALL=LIVE_PARTIAL（10/26首次新版02:30 ingestion鏈與新週自然備份尚未到期，owner/admin UI已驗收）｜唯一剩餘入口=SEQ-04下一必要自然時點一次驗收，無需重派Stage、重跑備份或新增Scheduler`。

收據判定：Release、migration069／VM、PG隔離還原、四Job 8/8、API 100% 已通過。歷史切換 #40162679929 `permission_denied` 及回復，之後 #40163099454 精確查出 target SA actAs NOT_GRANTED；使用者於Cloud Shell僅授權 `janus-ci` 對指定 `janus-ingestion-scheduler` SA 的 `roles/iam.serviceAccountUser` 並讀回。重新觸發 [#40163729460](https://github.com/tommylin15/janus-omniforge/actions/runs/40163729460) 最終SUCCESS，receipt: `phase=PASS`、`previous_cron=30 * * * *`、`new_cron=30 */2 * * *`、`scheduler_enabled=true`、`target_identity_unchanged=true`、`gcp_new_resources=0`；獨立GCP [#40163927739](https://github.com/tommylin15/janus-omniforge/actions/runs/40163927739) 再讀到同值、target hash一致、IAM update/actAs=GRANTED。14:30自然tick已由#40170098722的Scheduler執行紀錄（HTTP200）、Cloud Run REST最新Controller execution（created UTC06:30:00；start UTC06:30:16；complete UTC06:31:52，CONDITION_SUCCEEDED）證實PASS。首次gcloud list未顯示新execution，已交叉改用Cloud Run REST確認。新版02:30 ingestion需等2026-10-26 02:30 Asia/Taipei自然收取完成後讀回，不能用今天舊版失敗或Controller成功代替。其餘有界驗收維持NOT_VERIFIED，不增添獨立排程。

### SEQ-04 新兩小時自然Controller收據（2026-10-25 14:30 台北；PASS）

- [GitHub唯讀 #40170098722](https://github.com/tommylin15/janus-omniforge/actions/runs/40170098722) completed/success；Scheduler `lastAttemptTime=2026-10-25T06:30:00.865962Z`、cron=`30 */2 * * *`、Asia/Taipei、ENABLED；Cloud Scheduler execution log 06:30 HTTP 200；Cloud Run V2 REST `janus-batch-controller` execution create UTC06:30:00.943455、start UTC06:30:16.601901、complete UTC06:31:52.439218、Completed=CONDITION_SUCCEEDED。首次CLI listing漏新紀錄，交叉用v2 REST得到完整收據。**自然Controller tick=PASS；不是新版市場收取成功的證據**。
- 下一個新版02:30 ingestion自然時點為2026-10-26 02:30（台灣時間）；驗收需讀新occurrence狀態、actual Cloud Run Job與Core data date／artifact，不使用10/25舊失敗推論新版。無須等待24h才能推進其他工作。整體結案判定：**SEQ-04=LIVE_PARTIAL／NOT_CLOSED**；部署與自然Controller tick可獨立標PASS，但必須保留實際未執行的清理apply／現役catalog與資料鏈驗收。Owner／Admin無登入憑證時為`AUTH_REQUIRED／NOT_VERIFIED`，不得拿匿名401作正向驗收。

### SEQ-04 即時有界驗收收據（2026-10-25；不等於全系統live PASS）

- [備份／Controller #40164713512](https://github.com/tommylin15/janus-omniforge/actions/runs/40164713512) workflow SUCCESS。executor timer active/enabled、舊direct timer inactive/disabled；最近六筆每日備份succeeded，2026-10-25最新備份40,595,834 bytes。Control中同日ledger-backup 00:30 occurrence仍running、02:30另一筆succeeded；每日備份狀態與排程occurrence不可混為同一PASS。
- [完整有界唯讀 #40165435450](https://github.com/tommylin15/janus-omniforge/actions/runs/40165435450) workflow SUCCESS，分項：Stage 48h依PG有效lease17及完整GCS inventory452物件得到 `PASS_DRY_RUN`、計畫220物件／42,538,112 bytes、held_active_objects0，實刪0；Private備份retention `DRY_RUN_PASS`：8 daily／2 monthly／0 weekly，計畫刪1 daily、其餘0；最近8份PG daily均succeeded，但8筆retention_status為pending，**不能算清理已apply**。23xx/28xx公共OHLCV各有真資料；API buildSHA/health 200，Owner/Admin未登入皆401；Core/Mart/Private bucket之Iceberg metadata文件各可讀，但沒有驗證PG catalog指到的current snapshot。兩個較大bucket只完成有界metadata樣本，不能冒充完整bucket inventory。
- Live發現：2026-10-25 02:30、07:30 ingestion occurrence為FAILED，歷史failed收據橫跨SEQ04部署前（不能直接證明目前新版失敗）；12:31 analysis-queue仍標running。需以原工作ID／live lease／Job執行收據核對，不大量重派、不刪記錄、不當作已成功。
- 已驗：14:30 Scheduler自然Controller成功（#40170098722，HTTP200與Cloud Run REST completed success）。仍未驗：Stage按原worker fence有界generation刪除與bytes讀回；Private每日retention實際apply／週副本創建及PG欄位轉終態；Iceberg catalog current pointer；Owner／Admin真正登入與snapshot/UI一致性；2026-10-26 02:30新版ingestion→Core產物。既有GCP兩小時配置仍PASS，不重新建Scheduler，不等一整天才開始其它獨立工作。

### SEQ-03 四階段紀錄（2026-10-25）

`SEQ-03｜文件設計=REVIEWED／CONTRACT_UPDATED｜程式開發=COMMITTED（b46e38822410f414d78807f101a93f12479d2c93／246aaac277e5baab1ccfb5eb9c753fbf6cb61570）｜測試驗收=OFFLINE_PASS（CI #40152197002，source 246aaac；234 Python、9 non-fatal warnings；API270／7 skipped、Mart247、Ingestion209）／LIVE_DEFERRED_TO_SEQ-04｜部署=DEFERRED_TO_SEQ-04｜唯一下一入口=SEQ-04／文件設計`。

依AI任務卡逐類列明PG Owner原始資料、Private GCS／Iceberg、Core／Mart current、模型與報告可備份或可重建邊界；原有migration069只新增狀態欄且可重跑，不重作或聲稱已上VM。新程式對daily immutable碰撞fail-closed，週月保留首成功副本與已有archive讀回，隔離PG還原增加現金anchor／觀察設定／Owner孤兒檢查，GCS依賴明示未被PG dump備份；retention週鍵拒絕非週一。stage48h／current-only＋7天 orphan／7-4-6／刪除3-1-1上限不變。先前CI #40151958279 測試因引號判斷過嚴失敗，修正後CI #40152197002 PASS；實際migration069重跑與資料還原仍留SEQ-04。SEQ-04依WI套migration→VM→Controller並實作隔離restore、GCS current files讀回與有界retention apply，未驗不算完成。

### SEQ-02 四階段紀錄（2026-10-25）

`SEQ-02｜文件設計=REVIEWED／CONTRACT_UPDATED｜程式開發=COMMITTED（功能 72361a2910d43eca06f6ef9aaaee220553a40c1e；相容修正 9f0cd4477d0f6cb1fe653b23979e8fd76c6672fe）｜測試驗收=OFFLINE_PASS（220 Python／9 non-fatal warnings；API 270；Flutter User PASS）／LIVE_DEFERRED_TO_SEQ-04｜部署=DEFERRED_TO_SEQ-04｜證據=CI #40151187692 SUCCESS、Flutter #40151028800 SUCCESS；失敗 #40151028971 已修復｜唯一下一入口=SEQ-03／文件設計`。

對照 main 程式確認：交易帳本／修正／沖銷和原有 Private Pipeline、工作區快照／Owner API 已存在。本輪補現金 change_log、觀察清單增刪／排序及現金／券商／投資設定的重算觸發、工作區 payload 的 cash/broker/change 版本、背景 worker 對並行 owner change_version 的完成 fencing，以及 Flutter 關注頁操作後提示。未改 canonical 帳本、成本法、私人資料授權、GCP 排程或 migration；workspace_snapshots 僅 payload 相容擴充。原始 CI #40151028971 的完整離線測試因舊 fixture 未含新版選填 payload 欄位而 219 PASS／1 FAIL；修復後同 SHA `9f0cd44` 的 CI #40151187692 為 `completed/success`，`bash scripts/test-unified-batch.sh` 220 PASS／9 non-fatal warnings，API selective 270 PASS；Flutter User 全流程 #40151028800 `completed/success`（含 Flutter analyze 與 test，來源為功能 commit `72361a2`，後續修正僅 Python 快照選填欄位）。不同測試集不加總。SEQ-02 文件／程式／離線階段可交接 SEQ-03；本任務仍需 SEQ-04 的 Dev Owner／API／UI 讀回才能整項 CLOSED。

### SEQ-01 四階段紀錄（2026-10-25）

`SEQ-01｜文件設計=REVIEWED／CONTRACT_UPDATED｜程式開發=COMMITTED（7ab83e0aab287d10240efe84e4570cc5ff9eec57；CI整合4241bf40b94b5a75ffee235b9ef0b52b5eb5a271）｜測試驗收=OFFLINE_PASS（Python217、Flutter7、Controller99；9項non-fatal warnings）／LIVE_DEFERRED_TO_SEQ-04｜部署=DEFERRED_TO_SEQ-04｜證據=CI #40148605544 SUCCESS（原 #40147708243 FAILURE→#40147914267 SUCCESS）｜唯一下一入口=SEQ-02／文件設計`。

已於 GitHub Actions #40148605544、來源SHA `4241bf40b94b5a75ffee235b9ef0b52b5eb5a271` 執行 `bash scripts/test-unified-batch.sh`（217 passed、9 non-fatal warnings，含 `bash -n`）及 `cd apps/user_app && flutter test test/admin_batch_dashboard_test.dart test/admin_overview_batch_test.dart`（7 passed），另 Controller CI 99 passed。SEQ-01 文件／開發／離線階段已具交接條件；新時段、migration、Dev Runtime／Scheduler 實機驗收依SEQ-04部署後確認，不冒稱live PASS。證據摘要見[Operations](spec/operations-and-testing.md)。

## 四模型正式上線與第二版邊界

Quant、Risk、Fundamental、Valuation **全部列入本次正式serving／版本／報告／UI／部署範圍**；不是只規劃、不以baseline或research-only代替完成。採既有可發布artifact，不要求先調參或重訓；若缺檔，列明角色、必要檔案與影響，不能捏造ACTIVE。CEO是整合層，Event只保留相容事實，沒有第五模型。

原 DATA-RELEASE-PREFLIGHT／FACTOR-FACTORY／D07 X/Y 的必要推論一致性併SEQ-06；全面研究資料重整、四模型調校／新增因子／實驗與VAL-MIN30後續改善移至 [2027年第一季第二版](parking-lot.md#v2-2027-q1)。不阻塞本次正式上線，不建立自動啟動排程。

## 不重開與未授權範圍

C1-A、P0-2、OPS-P0-1、A-CHANGE、D01～D06、FINOPS-AB、研究稽核精簡保持既有有界結案。新備份政策驗收歸SEQ-03／04，不把歷史故障重開。
取消：逐來源稽核、全歷史PIT／名冊／公司行動重建、自然長期觀察、新20日cohort等待、例行週月模型稽核、第五模型、舊GAS/BQ/月度重訓。
暫不做：C1-B實體刪表欄、新付費來源／資源、production環境建立／IAM擴張、站外推播及其他 [Parking Lot](parking-lot.md)。本次「正式上線模式」指既有Dev個人真實服務中的四模型正式運作，不自動授權新建GCP production環境。

## 2026-10-25 分析因子與報告頻率增量（併原順序）

[分析Mart SPEC](spec/analyst-input-mart.md)／[AI驗測WI](runbook-analyst-input-mart-ai.md)。本次CODE／DOC已交付，TEST／LIVE／UI均NOT_VERIFIED，不新增SEQ編號。

| 原項 | 增量與仍未完成條件 |
|---|---|
| SEQ-01 | 15月營收缺口補收、TWD／千元共用；深度target掃描與共用benchmark；離線測試已過，既有Dev Job與真資料讀回由SEQ-04驗測 |
| SEQ-05 | 補真實EPS／BVPS與估值有效月；不因新Mart而捏造已足量 |
| SEQ-06 | Core→analysis artifact已寫；四模型真artifact feature schema、Valuation會計mapping與正式推論接線待完成；必要train/serving parity本版做、調校留Q1 |
| SEQ-07 | 新增週期＋資料變更事實報告及重用狀態；四ML結果、Owner history／API／UI完整接線與日期語意待驗；CEO仍按需 |
| SEQ-08 | 集中驗2330／2882及既有持股觀察股的真實因子覆蓋→模型→報告UI，不能以新程式存在稱PASS |

### SEQ-06 四階段紀錄（2026-10-25）
`SEQ-06｜DOC=UPDATED／CODE=COMMITTED／OFFLINE=PASS（67a158512e7c0fb73d5740ec71a6824923aafda8；#40174399997 SUCCESS、#40174400071 236 passed／1 warning；真模型artifact非本次fixture）／GCS_ACTUAL_QUANT_FUND_VAL=UNKNOWN／RISK=沿既有 ACTIVE gate 無變更／VAL_MODEL_ACCOUNTING=BLOCKED（尚未建立正式一致映射）／DEPLOY=DEFERRED_TO_SEQ-08／下一入口=SEQ-07（報告、Owner history、UI接線）。` 本項保留四個真 ML artifact／schema 可用性證據缺口；不以 deterministic baselines 或 Research Notebook 代替。沒有新增重訓／長期 OOS 稽核等待門檻。API／登入 UI live 一律由 SEQ-08 收據判定。

### SEQ-07 四階段紀錄（2026-10-25）

`SEQ-07｜DOC=UPDATED／CODE=COMMITTED（f9ace32b795e6c1895901e7750f18be2f57da575）／OFFLINE=PASS（Python #40175446096 275 passed／7 skipped／2 warnings；#40175926343 272 passed／7 skipped／2 warnings；Flutter + PWA #40175926335 SUCCESS）／MIGRATION=NOT_REQUIRED（沿既有 private.specialist_product JSONB）／DEPLOY=DEFERRED_TO_SEQ-08／LIVE_OWNER_LOGIN_AND_GATEWAY=NOT_VERIFIED／ARTIFACT_GCS_AND_VAL_ACCOUNTING=沿SEQ-06已知缺口／唯一下一入口=SEQ-08`。首輪Flutter #40175446120、修正過程 #40175734768／#40175871947 失敗，根因依序為測試mock資料放錯、按鈕超出800×600 test viewport；後以report fixture修正、scroll-to-visible及Gateway失效事實報告回退測試修正，最新 #40175926335 成功。未執行Dev部署或修改任何Registry、真實持股、快照與付費API。

### SEQ-06 補充：四模型發佈授權及真權重核對（2026-10-25）

使用者明確核准全部四模型發佈，覆蓋 2026-10-23/24 研究包 `publication_allowed=false` 作為**目前決策授權**；不改寫原研究包歷史狀態、重播或 OOS 效用。已實際在受控本地環境下載並解碼真實 XGBoost UBJ：Quant 15因子 SHA `3fb509cb7ca8aa5e4a0ec3ca9139a1d355995478a624e1043853f59500cbffe9`（8個test vectors重播誤差0）；Risk12研究 refit SHA `e00d302b082fb135991dc4e6f146cf4b9b7dbb56311daae27539564a629e05eb`（只有研究固定cohort checkpoint，非全期正式重訓）；Fundamental XGB15 RC1+5% 拒絕政策 SHA `05fa3167f10c650389c4e481c3e3a7de8a2b70f9133ad867f0404c3eb9758b0c`；Valuation v26 fold2026 PE `56060b37fb1c18efa9ba3e5c7352b10eca12c8d13990bc6031cdfad15d3bc610`、PB `c0984c82039307788e2af4c962a5e7376bdd2b29a30cecfcff557a91811ffe7a`（兩組各5 vectors重播誤差0）。總計四角色五份權重。使用者端已產生兩份本地 zip（四角色 candidate bundle及Valuation PE/PB dual-head bundle），**GitHub/Drive/GCS沒有自動代替它們存放**；model registry 不因 ZIP 存在而被更新。

GCS DEV [#40177858431](https://github.com/tommylin15/janus-omniforge/actions/runs/40177858431) completed/success、gcs_writes=0，精確四指標讀回：Risk `DETERMINISTIC`、Quant/Fundamental/Valuation `POINTER_MISSING`。本次缺口是實際服務與候選模型不相容，而非人工核准待辦：Risk ACTIVE code pin 8X、Quant current analyst X=11 與研究 XGB15不同、Fundamental X=9 與 RC1 XGB15/abstention不同、Valuation 原單頭指標不能同時提供logPE/logPB，且需對正式Core XBRL來源五因子驗證。已加 `valuation_ml_mapping.py` 接真Core MOPS income YTD/balance snapshot（真Core單位TWD、不重乘1000，映射研究 `roe_proxy` 非一般ROE），3項測試及 CI PASS；尚未做Mart live snapshot正向驗收。不得以 User approval 當作Runtime/Serving PASS或不經測試直接覆寫Registry。唯一正式部署入口依舊為SEQ-08。

### SEQ-08 四階段紀錄（2026-10-25；首次 predeploy）

`SEQ-08｜USER_DIRECT_NEW_MODEL_REPLACEMENT_APPROVED（四角色不再詢問、無舊模型相容及模型回復前置）／DOC_UPDATED／CODE_COMMITTED（810b0fb6、e7e99b70、e415048c）／OFFLINE_CI_PASS（#40179984749 selective、#40179984775 analysis/Postgres，均為e415048c）／GCS_CREATE_ONLY=NOT_EXECUTED／FIVE_UBJ_PRODUCTION_SERVING=NOT_VERIFIED／REGISTRY_AND_PG=NOT_SWITCHED／MART_API_FLUTTER=NOT_DEPLOYED／LIVE_OWNER_REPORT=NOT_VERIFIED／OVERALL=PARTIAL。已新增 create-only候選導入工具、確切新權重SHA檢查及四組測試，沒有直接接觸GCS或切 ACTIVE。兩輪新fixture CI 失敗已修並保留歷史。下一個唯一動作仍是 SEQ-08：取得真實五UBJ與 schema 可讀輸入 → 真hash candidate讀回 → 完成12/15/15/5×2 serving parity → 本版Release、Dev發布及有界產品鏈驗收。`
