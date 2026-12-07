# Janus — Parking Lot／暫不做

> **2026-10-24 研究精簡決策優先**：本文涉及獨立資料稽核、逐來源補證、全歷史 PIT／精確時間校準、例行週月稽核及自然驗收等待的要求已取消，不再是待辦或發布前置。依 [研究精簡政策](spec/research-simplification.md)，保留必要日期／單位、基本防洩漏與操作安全；歷史證據不改判 PASS。


更新：2026-12-07

用途：保存目前**不做**、不計入專案未完成度、也不應阻塞 foreground／completion 的構想、未來可能需求與已接受缺口。

這不是 active backlog。只有使用者日後明確決定「要做」，項目才重新移回 [`todo.md`](todo.md) 並取得明確順序與 acceptance；不得因本文件存在就自行開工。


<a id="ps-uat-deferred-2026-12-07"></a>

## 2026-12-07｜個人策略與四時段報告 `PS-UAT`（暫緩移出 Active TODO）

- **狀態**：`DEFERRED_BY_OWNER` / `NOT_VERIFIED`（2026-12-07 使用者明確指示暫緩移出 [`todo.md`](todo.md)；非驗收通過，不冒充 `PASS`）。
- **既有已部署範圍（保留不動）**：Dev `/app/` 已部署個人策略獨立分頁（`apps/user_app/lib/personal_strategy.dart`，自 `f08a1b72` 起預設僅限 Admin Email 可見）、S/A/B/C 觀察池管理（`final_watchlist.dart`）與 OmniAgent Gateway（`gemini-3.5-flash-lite`）背景 Worker；草稿保存收據見 [personal-strategy-draft-gateway-2026-11-02.md](archive/personal-strategy-draft-gateway-2026-11-02.md)。
- **未驗證與限制保留**：實際點選「產出個人策略並生效」與四時段報告（盤前／盤中／盤後／週六）端到端生成、以及付費版 API Key / 模型切換均未執行（`NOT_VERIFIED`）；背景 Worker 不支援 Google Search / grounding，且 snapshot 仍讀舊 `private.specialist_product`（尚未整合 2026-11-23 `StockInsightV2`）。
- **重啟條件**：日後若使用者決定重啟個人策略與四時段報告實機驗收，再將 `PS-UAT` 移回 [`todo.md`](todo.md)。


<a id="future-stages"></a>

## 未來分期規劃與 AI 交接（2026-10-25）

[完整適度性／工具比較／效益排序／WBS](future-development-stages.md)與[四階段 AI 指示](future-development-stages.md#ai-handoff)已整合。以下全部為 **PLANNED／NOT_STARTED**，不是第二條 Active queue；本次只授權文件整合及提交。

| 暫定規劃 ID | 獨立上線切片 | 啟動條件 |
|---|---|---|
| PLAN-01 | 私人研究假設、證據與報告變化關聯 | SEQ-08結清後，由使用者指定 |
| PLAN-02 | 私人曝險與唯讀交易情境 | 完整估值／現金契約可用，另行啟動 |
| PLAN-03 | 精選外部資訊；03A站內、03B可選單一站外摘要分開發布 | 具體資訊缺口；03B另需通道／收件範圍授權 |
| PLAN-04 | 單一產業關係與領先指標 | 有研究問題與可維護來源，無增益可暫緩 |
| PLAN-05 | 四模型第二版，Quant→Risk→Fundamental→Valuation逐項改善 | 約2027 Q1明確啟動；沿下方第二版邊界 |

PLAN-05不依賴PLAN-01～04；屆時可依效益由使用者重排，但仍只啟動唯一TODO中的指定項。已有A-CHANGE與SEQ-05～08能力不重做；不新增第五模型、全歷史稽核或盤中串流。詳細文件只保存設計與交接，本檔仍是未啟動狀態的唯一入口。

## 2026-10-10｜CI/CD 已接受的加強驗收豁免（不列待辦）

使用者決定目前個人使用的 Janus dev 不必追加四項加強／歷史相容性驗收，均記為 **`WAIVED_BY_OWNER`（範圍決策 PASS、實測未執行）**，不影響本次已實測通過的 GitHub Actions → GHCR → Cloud Run 新版 CI/CD 結案，也不得未經重新排程自行執行：

- Jobs 舊映像真實 rollback drill：`NOT_VERIFIED`（已驗證可回復基準、8/8 canary，沒有真的切回舊 image）。
- 固定 Preview 更新後故障的 GCP live restore drill：`NOT_VERIFIED`（正向／冪等 live 與 mock fault-injection PASS）。
- Private Pipeline 舊 AR 時期完整 config parity：`NOT_VERIFIED`（現行 baseline 有驗證，但無舊版完整快照）。
- 受保護 Research Job 舊 AR image 可恢復性：`BLOCKED`（不屬目前四 Job GHCR rollout target）。

以上是「**不用做且不阻擋本階段 CI/CD PASS**」，不是把 `NOT_VERIFIED`／`BLOCKED` 改寫為實測 `PASS`。既有 release mutex／lease、image digest、fail-closed、可回復基準、Secret 和資料保護繼續維持；歷史 evidence 見 [2026-10-10 GHCR API 驗收](archive/cicd-ghcr-api-promotion-2026-10-10.md)。

## 0. 個股預警與通知（2026-10-05 明確暫緩）

2026-10-09：舊 CI/CD Revision／映像／GCS／AR 資產清理目前不做，不計入新版 GitHub Actions → GHCR → Cloud Run 驗收；既有工具與歷史盤點只供日後參考。發布互斥、登入驗收與回滾仍屬 active scope。

2026-10-21 方案A已將站內盤前/盤後、變化生命週期與後續核對移至[TODO](todo.md)的A-CHANGE。仍暫緩的只有[站外通知/盤中即時預警](future-market-alerts.md)，不包含已核准站內分析。

## 1. Pilot observation／Production 才需要的工作

以下不再以 active TODO checkbox 表示：

- `WBS-8-DEV-PILOT-RUN` 的六個月自然 Scheduler／ingestion／analysis、backup／restore、outcome、usefulness、cost、manual intervention、recurring failure、security／privacy evidence。自然 evidence 仍由 [`pilot-operational-evidence.md`](archive/document-cleanup-2026-10-25/pilot-operational-evidence.md) 保存，但沒有新事件時不製造人工工作。
- `WBS-8-PROD-GO-NOGO`。
- Production PostgreSQL topology／HA／replica／backup／retention／成本重設計。
- Production 付費 backup／restore 演練。
- Production 人工批准。
- 新 GCP service、HA／replica／multi-region／GKE 或只為架構整齊而新增的 infrastructure。

目前 `dev` 仍是個人使用階段的真實 parallel-live 環境；以上項目不構成目前功能未完成。

## 2. 已接受的資料缺口／完整歷史回補

目前不追求每個 dataset／symbol 100% 完整，也不把已通過 acceptance 的 source-level missing 永久掛在 TODO。

暫不做：

- 將 全上市櫃各資料集追補到 100%。
- 為了消除 `partial` 標籤而逐筆追補來源本身缺檔。
- 全市場／全標的完整財報歷史、12 月／12 季等歷史回補到「無缺口」。
- 既有 FinMind financials blocker 的替代接線，只為補齊 100% 而新增來源。
- 離榜持股 future-feed 的全面 source expansion，只為消除歷史 `partial`。
- day-trading 等已在既定 coverage 門檻內的殘餘缺值逐筆追補。

既有 WBS-3 coverage acceptance 已依使用者核准門檻完成；已接受缺口仍維持原 provenance／missing semantics，不因 `WBS-3-DATA-SUPPLEMENT-V1` 結案就要求補到 100%。五分析師目前 contract 的第一版資料補強與資料用途／缺值語意已由 [`WBS-3-DATA-SUPPLEMENT-V1`](wbs/wbs-3-data-supplement-v1.md) 依資料優先條件完成；超出該第一版的通用 Evidence Gap Resolver／無界歷史補齊仍留在本 Parking Lot。

依使用者「有資料優先」接受的第一版限制：歷史首次公告與原始更正版次未證明、EPS 股本口徑與 ROE 平均權益不足、同業基準缺值、事件 severity 未映射及部分 20／60 日籌碼窗口不足。保留 unknown／missing reason，不造數值；未來若要擴充，須另行授權。排程長期自然運作觀察納入 Pilot；不新增工程 TODO。

## 3. 深度行情／未核准來源擴張

暫不做：

- 分 K／Tick 全面收集與獨立排程。
- 未核准來源的 executable adapter／排程。
- Yahoo Finance 在沒有明確授權前作 executable runtime source。
- 額外 AI role、非必要 analysis dashboard。

來源候選、授權狀態與技術研究可保留在規格／決策文件，但不因存在候選就形成 active TODO。

## 3A. Data Supplement 後續擴張 S3～S6

`WBS-3-DATA-SUPPLEMENT-V1` 只做 S0～S2。以下 S3～S6 目前明確**不做**，不計入第一版 completion，也不阻塞五位分析師目前版本的 daily-operation gate：

- **S3 — News Research Layer**：新聞來源 admission、文本正規化、dedup、entity-to-symbol、source authority、研究型摘要／事件抽取；未核准來源不得建立 executable adapter。
- **S4 — Supply-chain Evidence Expansion**：供應鏈 ontology、公司／產品／客戶／供應商 graph、demand／orders／capacity／shipment／inventory 等外部 evidence；既有研究材料保留，但不因研究構想存在就建立 production ingestion。
- **S5 — Broker Research／Consensus／Target Price Source Evaluation**：券商研究、consensus、目標價、revision history、license／retention／PIT contract 與 source admission；沒有明確合法來源與授權前不接線。
- **S6 — Social／Podcast／Alternative-source Expansion**：社群、Podcast、alternative data、sentiment／buzz／AI alert 等；只有日後有可量測增益、來源合法性與成本證據時才重新評估。

若日後要啟動任一項，先由使用者明確移回 `todo.md`，再建立 source authorization、PIT、retention、provenance、consumer contract 與 acceptance；不得由模型 `missing_information` 自動觸發。

## 4. 個人化／文本與深度追蹤擴張

暫不做：

- 另建個人化公開 Mart analysis 流程，只為增加 individualized research depth。
- 通用文本正規化、dedup、language、published time、entity-to-symbol、source authority Core tables 的全面擴張。
- sentiment／buzz／AI alert 等額外 Mart 產品。
- 深度追蹤 demand 的進一步 cadence／retention expansion，超出目前 Watchlist／持股與既有研究需求者。

## 5. Pilot Mart AI evaluation 擴張

暫不做獨立 `WBS-8-PILOT-MART-AI-EVALUATION` active checklist。若目前 foreground `WBS-5-MART-AI-PROVIDERS`、CIO、rerun/cache 的 acceptance 已自然產生 provider failure、latency、quota、cost、manual intervention 等 evidence，可照實保存；不另為了「填 evaluation TODO」製造工作。

## 6. PIT／Outcome／治理校準

2026-10-21：A-CHANGE的小型觀察結果及D07既定5/20日成熟標籤、baseline/OOS/校準已納入各自契約，不受下方通用pipeline暫緩限制；其餘未排程平台擴張仍不做。

暫不做：

- PIT outcome／sample payload 額外 GCS／Iceberg productization。
- 5／20／60 交易日 outcome pipeline。
- relative benchmark、MFE／MAE、coverage evaluation。
- 額外 publication-time／provenance exclusion dataset，只為 calibration 而建立。
- weights／40-60 thresholds walk-forward。
- 正式 governance revision proposal，只因 roadmap 項目存在而提前產出。

`WBS-3-DATA-SUPPLEMENT-V1` 已完成目前研究所需的資料用途／時間語意邊界；未證明的歷史首次可得性仍為已接受限制。額外歷史 PIT 重建、calibration／productization 擴張目前不做，不因舊 minimum floor 自動重開。

## 7. 完整 device／A11y／release matrix

暫不做完整矩陣：

- Flutter Android／iOS／Web 全 phone／tablet／desktop breakpoint matrix。
- iOS Safari、Android Chrome、iPad Safari 全面矩陣。
- VoiceOver／TalkBack 全面 acceptance。
- WCAG AA 全產品矩陣。
- 全主要控制 44×44 專案級掃描。
- K 線 pan／zoom／tooltip／替代表格完整 accessibility package。
- 全 Dialog focus-trap／Escape／restore／scroll-lock 專案級掃描。

目前實際使用裝置或既定 final visual acceptance 中真正需要的相容性，應直接寫進對應 active WBS acceptance；不再用一長串泛化 checklist 掛在 TODO。

## 8. P4 資料品質校準擴張

暫不做整組 P4 roadmap：

- coverage-tier source health telemetry 全面擴張。
- 全套跨源一致性、null profile、freshness、coverage、schema drift、outlier、corporate-action DQ ruleset。
- market regime／sector rotation／topic uncertainty／candidate health／private PnL quality discount calibration。
- 獨立 Admin DQ dashboard／quarantine drill-down／quality revision diff。
- UI case regression set 專案化與 30% gate 重校。
- production-grade DQ revision proposal。

目前真正發生且會影響 correctness 的 DQ bug 仍可在其 active WBS 直接修，不需先把整套 P4 roadmap 復活。

## 9. Research Context Pilot Evolution roadmap

以下 roadmap 仍不作 active TODO；其中原 `WBS-3-DATASET-COVERAGE-INVENTORY`／`WBS-3-RESEARCH-DATASET-GAPS` 的必要部分已被已結案的 `WBS-3-DATA-SUPPLEMENT-V1` 涵蓋，不再同時留在 Parking Lot：

1. `WBS-6-RESEARCH-CONTEXT-CONTRACT`
2. `WBS-4J-PRIVATE-RESEARCH-STATE-CONTRACT`
3. `WBS-5-RESEARCH-MART-CONTRACT`
4. `WBS-6-RESEARCH-CONTEXT-COMPOSITION`
5. `WBS-6-RESEARCH-CONTEXT-UI`
6. `WBS-6-CHATGPT-MCP-RESEARCH-CONTEXT`
7. `WBS-5-SUPPLY-RESEARCH-CONTEXT`
8. `WBS-3-NEWS-ALTERNATIVE-SOURCE-REVIEW`

其中 supply-chain／news 的未執行研究方向亦受上方 S3～S6 邊界約束。

## 10. Supply-chain research planning

Supply-chain ontology、Source Matrix、seed graph、signal contract、Pilot measurement／epoch planning 保留在既有 WBS／SPEC 作研究材料，但目前屬 S4，不作 active TODO，也不得因此建立 production ingestion、schema／migration、crawler、未核准 adapter、paid source、tick／high-frequency source、Mart implementation 或新 GCP resource。

## 11. 明確不重開的範圍

- Janus 舊 WBS-4C Chat／Agent 通用 runtime。
- Janus 內建 Chat／Ask Janus／Skills／通用 provider selector。
- 為純 cosmetic polish 建立獨立工程 WBS。

需要上述任何項目時，先由使用者明確決定「做」，再從本文件搬回 `todo.md`；在那之前不視為欠債、不影響專案完成度。

## 2026-10-15 唯讀交易情境影響（未排程）

可研究在既有試算加交易後權重／現金影響；先證完整估值與cash來源，缺分母不算。非自動下單，不擴張D01本輪驗收。設計見 [系統補強](spec/system-development-contract.md)。

<a id="v2-2027-q1"></a>

## 第二版｜預計2027年第一季再啟動

2026-10-25使用者決定：四模型本版先全部正式上線，其他研究調校約明年第一季再做。以下為DEFERRED，不是active queue、不設自動提醒／重訓／業務排程；屆時使用者指定才移回TODO並訂順序。

| 保留項目／舊ID | 文件設計（GPT-6 Astra） | 程式開發（GPT-6.1 Sol） | 測試驗收（GPT-6.1 Sol；研究解讀Astra） | 部署（GPT-6.1 Sol） |
|---|---|---|---|---|
| 研究資料整理：DATA-RELEASE-PREFLIGHT／FACTOR-FACTORY／D07-PRE／X/Y | 讀實際CURRENT／最新版本索引，界定新增因子與缺資料；本版必要serving一致性已歸SEQ-06，不重做 | 只補新實驗必要清洗／貼標／續跑Notebook；不全市場無界補收 | 有界驗排序、窗口、label、split與resume，保留真實結果 | 發布研究Notebook／manifest到既有repo／janusChatGPT；無Cloud Run／Registry部署 |
| Quant／Risk／Fundamental／Valuation調校與VAL-MIN30後續改善 | 先讀現有metrics與baseline；按Quant→Risk→Fundamental→Valuation順序，各限定一輪假設與停止條件 | 沿同套模型流程補必要因子／參數／切片；Risk不另開v2模型，第二版指改善階段 | 固定時間切分比較baseline，報適用指標、樣本數與限制；未改善亦可結案；已完成v25/v26不重跑 | 先交研究artifact／報告；是否替換正式模型須另獲當次指示，再沿既有受控發布與回復程序 |

AI啟動指示（本次不要執行）：先確認使用者已啟動第二版，讀PROJECT_RULES與此表，將確定範圍移回唯一TODO；按四階段操作，不重開取消的逐來源稽核／全歷史PIT／新cohort等待／例行週月評估。未授權前只保留規劃。
