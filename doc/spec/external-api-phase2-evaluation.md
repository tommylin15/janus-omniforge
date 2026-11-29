# 第二階段外部 API 授權條款與實測評估矩陣（PLAN-06 / AI-REF §7）

> **日期**：2026-11-29（Asia/Taipei）  
> **依據**：[`doc/spec/ai-stock-analysis-v2.md`](ai-stock-analysis-v2.md) §7、`02_執行細則與WBS.md` `PLAN-06`  
> **原則**：未確認 `llm_input_allowed: true` 前一律維持 `blocked_rights`，嚴禁進入 `AIAnalysisInput`；未經使用者核准，不開通任何付費 API。

---

## 1. 個股第二波候選 API 評估矩陣

| 候選來源 | 用途定位 | 費用／配額 | 授權與 `llm_input_allowed` | 台股（TWSE/TPEx）實況與實測 | 結論 |
|---|---|---|---|---|---|
| **OpenFIGI** | 證券識別對齊（Composite / Venue FIGI） | 免費（匿名 25 req/min、10 筆/次；免費 Key 25 req/6s、100 筆/次） | MIT / Public Domain（Bloomberg），可免費商用；預設標記：`llm_input_allowed` 可（僅識別碼中繼資料，無財報／預估） | TWSE 與 TPEx 共用 `exchCode: "TT"`（需設 `includeUnlistedEquities: true` 才可區分次級掛牌）。本機 VM 直連 `api.openfigi.com` 逾時（`NOT_VERIFIED` 20 檔實測命中率）。 | **可選備援**（僅供識別碼對齊，不急迫接入；既有 `control.stock_master` 已覆蓋） |
| **FinBridge** | TW 官方財報與同業估值 | 無獨立公開台股 API 定價 | 屬多市場 MCP 連接器專案（主打韓股 DART / 美股 SEC EDGAR），無獨立台股財報商業 API 條款 | 台股官方財報與法說公告已有既有 Core（TWSE/TPEx/MOPS）覆蓋。 | **不採用**（維持 `not_covered`） |
| **MarketAux** | 新聞去重線索 | 免費版 100 req/day（每次限 3 篇、Stats 0 實體）；付費 Basic 起跳 | 免費版可供內部／研究與 AI Agent 實驗，商業再分發受限；台股中文覆蓋與商業授權未核驗 | 尚未取得 API Key 與進行 20 檔台股實測。 | **維持 `blocked_rights`**（暫不串接） |
| **Newsflash** | 新聞去重線索 | 無公開統一標準定價與 API 規格 | 未確認 `llm_input_allowed` 條款 | 未實測。 | **維持 `blocked_rights`**（不採用） |

---

## 2. 總經看板候選 API 評估矩陣（僅限總經區，不進入個股 `AIAnalysisInput`）

| 候選來源 | 用途 | 免 Key / 實測結果 | 關鍵限制與發現 | 結論 |
|---|---|---|---|---|
| **Currency-api** (`fawazahmed0/currency-api`) | 匯率看板 | 免 Key，實測 `HTTP 200`（`date=2026-11-28`, `USD/TWD=33.00217414`, `USD/JPY=159.56166744`） | 開源 CDN（jsDelivr），涵蓋 `TWD` 與主要幣別 | **推薦（總經匯率主選）** |
| **Frankfurter** | 匯率看板 | 免 Key，實測 `HTTP 200`（`date=2026-11-27`, `EUR`, `JPY`） | 基於 ECB 來源，**實測不含 `TWD`** | **不適合作台幣主源**（僅供歐系主要幣別交叉參考） |
| **FRED** | 美國／國際總經 | 免費公部門 API（需免費 Key，120 req/min） | 免費可商用（部分嵌入第三方序列有獨立版權限制） | **推薦（總經指標主選，需申請免費 Key）** |
| **Econdb** | 全球總經／航運 | 實測 `CPIUS/?format=json` 回傳 **`HTTP 401 Unauthorized`** | 該端點需認證 Token | **暫不採用** |

---

## 3. 總結建議（M2 審查結論）
1. **個股分析管線（`StockInsightV2`）**：維持「既有 Core（TWSE/TPEx/MOPS）+ 確定性計算 + Gemini Hydrogen」路線，**不引入 `FinBridge`、`MarketAux`、`Newsflash`**；`OpenFIGI` 僅列為未來跨市場識別對齊之免付費備援。
2. **總經看板（若後續核准開發）**：匯率採用 **`Currency-api`**（已實測涵蓋 `TWD`），總經序列採用 **`FRED`**（免費 Key、120 req/min）。
