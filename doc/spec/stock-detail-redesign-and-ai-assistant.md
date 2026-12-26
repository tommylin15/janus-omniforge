# Janus / OmniForge｜個股介面改版與隨選 AI 助理規格書

> **日期**：2026-12-26（Asia/Taipei）｜**狀態**：`DEPLOYED_DEV_API_AND_JOBS_100`（Dev API `3e81b18a`＋四支盤後 Jobs `09ef7fbd`；Shioaji Proxy `052e8b64`；CEO 批次已退場；MoneyDJ ETF 成分股與快照差異公告 Live 實測 PASS）  
> **核定依據**：使用者於 2026-12-25 審閱 3 張 Android 手機介面視覺稿與 4 個精選 AI Skill 模組後，明確拍板啟動階段 1。  
> **主力裝置**：Android（階段 3 以既有 `apps/user_app` Flutter 程式碼直接打包原生 APK）。

---

## 1. 重大架構決策（覆蓋 `05_API與AI分析重構工作包.md` 批次 LLM 觸發）

1. **全面停用盤後批次 AI 抓取**：
   * 將 `jobs/intelligence-mart/intelligence_mart/market_cycle.py` 中 `MART_AI_INSIGHT_V2_ENABLED` 預設值改為 `"false"`。
   * 盤後批次僅更新純確定性行情、財報、籌碼、股利與 T1–T5 檢核規則；**常態批次 LLM 費用歸零**。
   * 保留 `ai_insight_batch.py` 供人工／特定除錯顯式觸發。
2. **改為「隨選 AI 助理服務」（階段 2 上線）**：
   * 由個股頁右上角 `AI` 按鈕開啟深色抽屜，點擊才呼叫串流 API（`POST /api/v1/me/ai-assistant/ask`）。
   * 裝載 4 個精選股市 AI Skill 模組（融合 `tradermonty/claude-trading-skills`、`anthropics/financial-services`、`exiao/investingskills`、`TauricResearch/TradingAgents`、`RKiding/Awesome-finance-skills` 精華）：
     1. **Skill 1｜異動歸因**（`最近為什麼漲？為什麼跌？`）
     2. **Skill 2｜技術與均線重點**（`K線與均線重點是什麼？`）
     3. **Skill 3｜財報與安全體檢**（`最新營收、EPS 與體質評估重點？`）
     4. **Skill 4｜多空對照與失效條件**（`一句話看多空關鍵／風險與失效條件`）
   * 嚴格遵守紅線：強制引用後端確定性事實包（`AIAnalysisInput`）、嚴禁 AI 自算數字／換算單位或輸出買賣喊單、附免責聲明、預設快捷題盤後快取 6 小時省 Token。

---

## 2. 個股頁資訊架構重整（單層 7 分頁 ＋ 去重複）

* **普通股 8 分頁**：`概覽`（預設） ｜ `走勢` ｜ `K線` ｜ `安全評估` ｜ `籌碼估值` ｜ `股利` ｜ `財報` ｜ `基本資料`
* **ETF 等非普通股 5 分頁**：`概覽`（預設） ｜ `走勢` ｜ `K線` ｜ `股利` ｜ `基本資料`
* **去重複清理**：
  * 移除原「長期走勢」底部重複的「重點事件與 AI 速讀」卡。
  * 移除原「深度報告（`FinalAnalysisPanel`）」文字牆與進頁預設呼叫 `/changes`、`/stock-health`。
  * 籌碼／估值／營收／EPS 圖表改為**點擊分頁後按需載入並快取**，不在首屏搶頻寬。

---

## 3. 確定性計算新規範

### 3.1 `安全評估`（7 項確定性規則，`safety-assessment.v1`）
| # | 項目 | 通過標準 | 資料來源／缺值處理 |
|---|---|---|---|
| 1 | 現金殖利率 > 4% | 最新現金股利 ÷ 最新收盤 > 4% | `dividends_v1` / `latest_close` |
| 2 | 年年填息 > 5年 | 近 5 年已評估現金除息填息率 100%（且 ≥ 5 筆） | `dividends_v1.filled_all_5y` |
| 3 | 連續配息 > 5年 | 連續配息年數 ≥ 5 年 | `dividends_v1.consecutive_dividend_years` |
| 4 | 上市櫃時間 | 掛牌年數 > 10 年 | `company_profile.listing_date` |
| 5 | 連續獲利能力 | 連續 ≥ 10 年獲利（不足 10 年誠實標示 `insufficient_data`） | `financial_ratios_v1` |
| 6 | ROA > 5% | 最新 ROA（優先取年化，次取累季）> 5% | `financial_ratios_v1.latest` |
| 7 | 本業佔比 | 本業佔比（營業利益÷稅前淨利）> 80% | `financial_ratios_v1.latest.core_business_ratio_pct` |

* 評級門檻：符合 `6–7` 項為 **`優良`**、`4–5` 項為 **`一般`**、`0–3` 項為 **`留意`**。

### 3.2 `股利` 近 5 年填息統計（`dividends-summary.v1`）
* 以 `control.corporate_actions` 歷年除息紀錄比對 `daily_bars`（除息前一日收盤價 `pre_close` 為目標，除息日起第一個 `high >= pre_close` 之交易日計為填息天數）。
* 輸出 `fill_rate_5y_pct`（近 5 年填息機率）、`avg_fill_days_5y`（平均填息天數）、`consecutive_dividend_years`、`filled_all_5y` 與 `history[]`。

---

## 4. 效能提速與三階段路線圖

* **階段 1（已部署 Dev API 100% `ff18b5b9` PASS）**：
  * 預設關閉盤後批次 AI（`MART_AI_INSIGHT_V2_ENABLED=false`）。
  * 新增確定性引擎 `packages/stock_safety_and_dividends.py` 與擴充 `repository.stock_dividends` 歷史列。
  * 新增聚合 API `GET /api/v1/public/stocks/{symbol}/overview`（1 次請求回傳 `header`、`detail_v2`、`price_day`、`dividends_v1`、`safety_v1`）。
  * Flutter `apps/user_app` 改為單層 7 分頁、`StockOverviewCache`（5 分鐘記憶體 LRU 快取）、延遲載入子圖、新增 `安全評估`、`股利`、`基本資料` 表格與 `AI 助理` 抽屜。
* **階段 2（已部署 Dev API 100% `ff18b5b9` PASS；真實 Gemini Key 實測 `NOT_VERIFIED`）**：
  * 新增 `packages/ai_assistant_service.py`（4 大精選 Skill：`change` / `technical` / `safety` / `bull_bear`＋自由提問、純公開確定性事實包、禁止買賣指令護欄與中性新聞豁免、6 小時 LRU 預設快取、每使用者每日配額上限、確定性降級模板）。
  * 新增 `POST /api/v1/me/ai-assistant/ask`（支援 JSON 與 SSE `text/event-stream` 串流模式）。
  * Flutter `FvAiAssistantSheet` 已接通 `/api/v1/me/ai-assistant/ask`，含模式標籤（AI 助理／快取秒回／確定性摘要）、動態延伸問題、「換一批問題」、按讚／倒讚與載入指示。
* **Dev 上版稽核紀錄（2026-12-25）**：
  * 正式部署 SHA：`ff18b5b9107cf15fa2815cff76e920f1bcb1ca6f`（Revision `janus-api-00761-yac`）
  * 回退基準 SHA：`c5a8baa2179215411a0cc819ebed8c255b5d1e81`（Revision `janus-api-00759-xil`）
  * CI / Release / Deploy Run IDs：`Flutter User App #51698078654`、`V2 CI #51698078629`、`PG Contracts #51697665563`、`Release #51698997094`、`0% Candidate #51699862179`、`Auth Boundary #51700892644`、`API-only 100% Promote #51701197922`（皆 **PASS**）。
  * 另順手修正 `ghcr-dev.yml` 休市日比對邏輯（`995764c4`，避免國定假日誤判盤中）。
  * **Owner 實測驗收（2026-12-25）**：`PASS`（確認階段 1、2 無問題）。
* **增量改版（2026-12-25 已部署 Dev API 100% `8aa883a1` / `janus-api-00763-dec`）**：
  * **置頂精簡列＋`概覽` 分頁（`bef14ae1`）**：將原上半部資訊（技術指標 4 格、60 日區間、我的持股、下次除息、法說會、安全徽章）移入新增的首頁分頁 **`概覽`**；置頂僅保留「個股名稱、最新股價、漲跌幅」一列與單層水平分頁列。
  * **股利分頁整併（`bef14ae1`）**：移除冗餘 `股利政策` / `除息日` / `除權日` 膠囊切換，整合為 3 格 KPI（`填息機率(近5年)`、`平均填息(近5年)`、`連續配息`）＋單一完整除權息明細表。
  * **ETF 專用 `基本資料` 三卡片（`8aa883a1`）**：於 `/overview` 新增 `etf_profile_v1` 契約；前端 ETF `基本資料` 改顯示 `持股策略`、`持股內容（成分股權重）`、`變化公告` 三卡片（尚未同步之官方欄位誠實標示 `pending_ingestion`）。
  * **Deploy Run IDs**：`Flutter User App #51717375534`、`PG Contracts #51717375437`、`V2 CI #51717375625`、`Release #51717719743`、`0% Candidate #51718538009`、`Auth Boundary #51718783617`、`API-only 100% Promote #51719002084`（皆 **PASS**；回退基準 `ff18b5b9` / `janus-api-00761-yac`）。
* **增量改版二（2026-12-25 已部署 Dev API 100% `e2e1d7ce`）**：
  * **個股頁預設分頁改為 `概覽`**：調整 `apps/user_app/lib/final_stock_detail.dart`，進頁與切換標的後預設停在 `概覽`（`summary`）。
  * **觀察股預設 2 欄暗色卡片牆＋確定性動能信號**：於 `services/api/app.py` 新增 `_watchlist_signal()` 並併入 `/api/v1/me/watchlist`（輸出 `強勢` / `偏多` / `中立` / `偏弱` / `弱勢` 天氣信號）；`apps/user_app/lib/final_watchlist.dart` 預設改為 2 欄暗色卡片牆（`#202024`），並保留 `watch-view-toggle` 按鈕可一鍵切換回列表模式；管理模式自動切回列表支援拖曳排序與編輯。
  * **ETF 官方基本資料管線與 Migration `086`（已上線）**：新增 `packages/etf_profile.py`（TWSE `t187ap47_L` 批次解析，提供追蹤指數、發行人、策略摘要與掛牌日）、接線 `packages/web_api/core.py` 與 `jobs/intelligence-mart/intelligence_mart/stock_detail_pub.py`（離峰非阻塞 upsert，保留 last-success），並已套用 **Migration `086_etf_profile_publication`**（`#51726766710` PASS；先前 `#51722768596`、`#51724484316`、`#51725655753` 經 Cloud Logging 查出 `psycopg.errors.QueryCanceled: statement timeout`，已於 `ff60d669` 加上 `SET LOCAL statement_timeout = '180s'` 與 `NOT VALID` + `VALIDATE CONSTRAINT` 修復）。
  * **4 支 Cloud Run Jobs Rollout（已上線，停批次 LLM 正式生效）**：
    * `jobs-baseline #51725651700`（回退映像鎖定 `e951f93a651916f6471780e5a205dcb86859488e` 與既有 config hashes）
    * `jobs-rollout #51727204707` **PASS**（18m39s；`attempt 89`，4 支 Jobs 全數切換至 `e2e1d7ce`，**`MART_AI_INSIGHT_V2_ENABLED=false` 與 `etf_profile_v1` 離峰寫入正式生效**）。
  * **Deploy Run IDs & Live 驗證**：`Flutter User App #51722461146`、`Release #51722773118`、`0% Candidate #51723669380`、`Auth Boundary #51723905822`、`API-only 100% Promote #51724227381`、`Migration 086 #51726766710`、`jobs-baseline #51725651700`、`jobs-rollout #51727204707`（皆 **PASS**；API 回退基準 `8aa883a1ea2db1d2a7f08773b2f600b1df8637b7`，Jobs 回退基準 `e951f93a651916f6471780e5a205dcb86859488e`）。線上 `build-id.txt` = `e2e1d7cec9450940abfa8fab7c2903c80c26f04b`；`/api/v1/public/stocks/0050/overview` 回傳 HTTP 200 且含 `etf_profile_v1`（`schema_version: "etf-profile.v1"`、`data_status: "partial"`、`dividend_frequency: "半年配"`）。
  * **未完成／誠實標註（`NOT_VERIFIED`）**：
    * **下次離峰排程實寫 `etf_profile_v1` 紀錄（`NOT_VERIFIED`）**：Jobs Rollout 剛完成，尚待下次離峰排程實際觸發後回讀 `/api/v1/public/stocks/0050/overview` 確認 TWSE `t187ap47_L` 欄位填入。
    * **ETF 成分股權重與調整公告來源限制**：TWSE `t187ap47_L` 僅含基本策略／指數／發行人／掛牌日，不含成分股權重與變化公告；相關欄位維持誠實標示 `pending_ingestion`。
    * **真實 Gemini API Key 實測（`NOT_VERIFIED`）**：尚無真實 Key 隨選呼叫之單日 Token 費用收據。
* **增量改版三（2026-12-25 已部署 Dev API 100% `ea6f7672`）**：
  * **雙層清晰信號（方案 B ＋ 三指標投票徽章）**：
    * 後端 `services/api/app.py` `_watchlist_signal()` 改為不混淆的單日動能詞彙：**`今日強彈`** / **`今日偏多`** / **`今日平盤`** / **`今日偏弱`** / **`今日轉弱`**。
    * 新增確定性 3 指標投票 `packages/stock_safety_and_dividends.py:compute_technical_bias_vote()`（與個股 `概覽` 完全一致的 `MACD(12,26,9)` + `KD(9,3,3)` + `MA20` 三票制）與批次 OHLCV 查詢 `repository.watchlist_recent_ohlcv()`，回傳 `tech_bias_label`（**`技術偏多`** / **`技術中性`** / **`技術偏空`**）。
    * 前端 `apps/user_app/lib/final_watchlist.dart` 卡片牆中段同時顯示大字天氣信號與小字技術面膠囊（`watch-tech-bias-$symbol`），解決「欣興／智邦單日大漲卻概覽偏空」的認知混淆；卡片高度調升為 `148.0 * textScale` 確保 200% 字體縮放零溢位。
  * **手動「重新更新」與開市盤中即時更新**：
    * 新增 `POST /api/v1/me/watchlist/quotes/refresh`（同步呼叫 `resolve_prices(identities, force=True)` 並正確解包 5-tuple）。
    * 前端新增右上角重新整理按鈕（`watch-refresh-button`），開市期間（週一至五 09:00–13:30 台北時間）每分鐘自動呼叫 `refreshLiveQuotes(silent: true)`。
  * **`已持有` 自動納入全部持股**：
    * `_build_watchlist_payload()` 自動合併 `repository.positions(user_id)` 中 `shares > 0` 但尚未手動加入關注的股票（標記 `auto_held: true`、`held: true`、`tier: "HELD"`），且自動從最近日 K 補齊缺值報價。
    * 前端 `我的關注 X/50` 僅計手動關注筆數，管理模式自動排除 `auto_held` 列避免影響拖曳排序與刪除。
  * **Deploy Run IDs**：`Flutter User App #51731198928`、`Release #51733816561`、`0% Candidate #51734577444`、`Auth Boundary #51734822364`、`API-only 100% Promote #51735021194`（皆 **PASS**；API 回退基準 `e2e1d7cec9450940abfa8fab7c2903c80c26f04b`）。另於 `6455e6d8` 補強 `ghcr-dev.yml` `release-tests` 的 `::error::` 摘要 annotation 並於 `ea6f7672` 移除暫時的 `jobs-baseline` notice 輸出以符合 AST 合約測試。
* **增量改版四（2026-12-25 已部署 Dev API 100% `99774f50`）**：
  * **觀察股清單新增 `ETF` 分頁**：於 `apps/user_app/lib/final_watchlist.dart` 新增 `_isEtfRow()`（依 `instrument_kind` 含 `ETF` 或代號 `00xx` 判斷）與 `ETF` 篩選分頁（`watch-filter-ETF`），並從 `A 池`／`B 池`／`C 池` 排除 ETF 集中管理（`全部` 與 `已持有` 仍保留顯示）。
  * **持股頁每張卡片改為深色 `#202024` 高對比配色**：於 `apps/user_app/lib/final_visual_common.dart` 抽出共用深色色票（`fvDarkCardBg`、`fvDarkCardBorder`、`fvDarkMuted`、`fvDarkGain`、`fvDarkLoss`、`fvDarkSignedColor`），並套用至 `apps/user_app/lib/final_ledger.dart` 每張持股卡片（白字股名、亮紅／亮綠損益與漲跌、淺灰股數／成本，缺值邊框改琥珀色提示）。
  * **Deploy Run IDs**：`Flutter User App #51763675507`、`Release #51763926532`、`0% Candidate #51764748817`、`Auth Boundary #51764992607`、`API-only 100% Promote #51765176117`（皆 **PASS**；API 回退基準 `ea6f7672db0df13f1d2215a3ee4b9314e933ed7a`）。
  * **Owner 實機 UAT（2026-12-25，`99774f50`）**：**`PASS`**（確認預設 `概覽` 分頁、觀察股 2 欄暗色卡片牆、雙層清晰信號、手動「重新更新」按鈕、`已持有` 自動納入全部持股、`ETF` 分頁與黑底 `#202024` 持股卡片皆通過）。
* **增量改版五（2026-12-25 已部署 Dev API 100% `140be967`）**：
  * **盤中即時報價統一 15 秒更新**：
    * 後端 `services/api/quote_router.py` 將 `TTL_SECONDS` 由 `60` 改為 `15`（與大盤指數 `INDEX_TTL_SECONDS = 15` 同步），並保留 `STALE_WINDOW_SECONDS = 120` 避免低量股誤標 `stale`；手動刷新維持 `MANUAL_THROTTLE_SECONDS = 10`。
    * 前端 `apps/user_app/lib/final_ledger.dart`（持股頁）、`final_watchlist.dart`（觀察股頁）與 `final_stock_detail.dart`（個股頁）之開市前景定時器統一由 `1 分鐘` 改為 **`15 秒`**。
  * **Deploy Run IDs**：`Flutter User App #51769040481`、`Release #51769335739`、`0% Candidate #51770133791`、`Auth Boundary #51770362766`、`API-only 100% Promote #51770542081`（皆 **PASS**；API 回退基準 `99774f50ea9b449b40224e93a68894099d9d5721`）。
* **階段 3（待後續啟動）**：`關注` 頁 2 欄卡片牆已完成並上線，階段 3 僅餘以同一份 `apps/user_app` 打包 **Android 原生 APK**。

---

## 5. 視覺稿索引
* Sheet 1（自選 2 欄卡片牆／K 線／走勢）：`mockup_01_watchlist_kline_1798159214378.jpg`
* Sheet 2（安全評估／籌碼估值／股利）：`mockup_02_safety_chips_dividend_final_1798159265368.jpg`
* Sheet 3（財報／基本資料／AI 助理抽屜）：`mockup_03_financials_profile_ai_final_1798159265402.jpg`
