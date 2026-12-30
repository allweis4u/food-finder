# 巷口 Food Finder

[![Tests](https://github.com/allweis4u/food-finder/actions/workflows/tests.yml/badge.svg)](https://github.com/allweis4u/food-finder/actions/workflows/tests.yml)

[English](README.md)

公司附近的餐廳、小吃、咖啡茶飲及甜點探索工具。FastAPI + Jinja2 + 原生 JavaScript + SQLite，只在本機使用，網址是 `http://127.0.0.1:8002`。

![問助理：查了什麼、結論和兩家店](docs/assistant.png)

![查詢結果](docs/results.png)

![在地圖上圈選區域](docs/area-map.png)

截圖裡的店家和評分都是虛構的，地圖是預設的範例區域（台中勤美附近）。

## 啟動（Windows PowerShell）

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8002
```

未設定 Places 金鑰時，自動進入虛構示範模式，包含示範區域及店家，可操作掃描、篩選與抽選。預設中心為台中勤美附近，**不代表你的公司地址**。請將 `.env` 的 `DEFAULT_LAT`、`DEFAULT_LNG` 改成公司座標，再重新啟動。既有區域位置不會隨設定改動。

Linux/macOS 使用 `.venv/bin/python`。本程式使用單一工作程序的記憶體及工作鎖，**不要使用 uvicorn 多 workers 或多容器共用資料庫**。

介面有繁體中文和英文，照瀏覽器的語言顯示，右上角的「EN／中文」可以切換。店名、地址和菜單是資料，維持原文；用英文問助理，它也會用英文回答。用詞統一列在 [docs/glossary.md](docs/glossary.md)。

## 問助理

`/ask` 可以直接用說的找店，例如「300 公尺內有什麼 150 元以內的麵」，也能接著追問。先在自己的電腦開啟助理（要裝好並登入 [Claude Code](https://code.claude.com/docs/zh-TW/overview)），視窗關掉就停：

```powershell
python assistant_worker.py
```

助理查的是你存的店家清單，剛裝好時是空的。想先用虛構店家試，照 [evals/README.md](evals/README.md) 開評測網站，再設 `FOOD_API=http://127.0.0.1:18002` 執行上面那行。

反覆呼叫工具的流程由 Claude Code 執行；工具、MCP 介面、排隊、答案核對和評測在這個專案裡。運作方式：

1. `assistant_worker.py` 領走問題，交給已登入的 `claude`。用幾個工具、查幾次、要不要放寬條件，由模型自己決定。
2. 模型只有三個唯讀工具：`search_shops`、`get_shop`、`catalog_overview`（`app/tools.py`）。它不能上網、讀檔或執行指令。
3. 工具在網站上執行，所以網站知道這一題查到哪些店、哪些金額。答案推薦了沒查到的店，或寫了資料裡沒有的金額，會退回重寫一次；再不對就不顯示文字，只列店家資料（`app/assistant.py`）。
4. 頁面上的店名、價格和距離直接來自資料庫，不用模型寫的。

金額以外的描述沒有逐句核對，例如「比較特別」是模型的看法。預設只查圈選的區域。訪客不能使用。

同一組工具也能接到其他支援 MCP 的 AI：

```powershell
claude mcp add food -- python /path/to/food-finder/food_mcp.py
```

評測題目、結果和限制見 [evals/README.md](evals/README.md)。

## Google 設定

1. Google Cloud 建立專案、連結帳單、啟用 **Places API (New)**。
2. `GOOGLE_PLACES_API_KEY`：後端專用金鑰，限制為 Places API；有固定出口 IP 時再加 IP 限制。金鑰不會送到瀏覽器。
3. 啟用 **Maps JavaScript API**，另建立 `GOOGLE_MAPS_BROWSER_KEY`，限制 HTTP referrer 為 `http://127.0.0.1:8002/*`。這是必須公開給瀏覽器的金鑰，請使用不同於後端的金鑰。
4. 不填任何金鑰即可使用 Leaflet 與 OpenStreetMap 街道圖圈選、命名及編輯區域。圖磚需可連網。若希望使用 Google 底圖，可設定瀏覽器金鑰，再執行 `docker compose up -d`。
5. 在 Cloud 設定 API 配額及預算提醒。預算提醒不會自動阻止支出。本機計數只記此工具送出的請求嘗試，不是帳單或整個專案用量。

Nearby Search 使用明確 field mask，包含 `rating`、`userRatingCount`、`currentOpeningHours`，會觸發 Enterprise 等級欄位；Details 更新亦可能計費。地圖載入另計 Maps JavaScript API 使用量。價格請見 [官方價格表](https://developers.google.com/maps/billing-and-pricing/pricing)。本工具不內建固定費率或費用估算。

## 每週更新

設定 Places 金鑰後，服務每 7 天自動更新一次。電腦關機時會在下次開機後補做，失敗時隔 6 小時重試。進度和結果在「抓取紀錄 → 每週更新」，也可以按「立即更新」。

- **每輪額度**：一輪最多向 Google 查 100 家（`weekly.py` 的 `FIRST_RUN`），第一輪順利跑完之後改成每週 50 家（`EVERY_WEEK`）。照「最久沒核對」的順序輪著查，所以幾週下來每一家都會輪到。這是為了不要一兩輪就吃掉每月免費額度的一大塊（上限見下面的 `WEEKLY_MONTHLY_LIMIT`）。找新店家走 OpenStreetMap、補菜單和價格走 AI 搜尋，都不花 Places 請求。
- **營業狀態**：每家店向 Google 查一次 `businessStatus`（Pro 等級）。店名相近且位置在 100 公尺內才算同一家。標示永久歇業的店會從清單隱藏，可在同一區恢復。暫停營業或找不到的店只列為「待確認」。
- **新店家**：從 OpenStreetMap 找圈選範圍內新出現的店。第一次執行或範圍改變時只建立基準，不會匯入既有的店。
- **菜單**：重讀已設定來源的店家，不會排入 AI 搜尋補查。
- **用量上限**：營業狀態查詢每月最多 1,500 次，可用 `WEEKLY_MONTHLY_LIMIT` 調整。要停用自動更新，在 `.env` 設定 `WEEKLY_UPDATE=false`。

## 操作

### 找店、看紀錄與 AI 補查

- 「本機店家」提供長期保存的清單。「我的區域」可編輯範圍及手動查詢，按「查看 Google 結果」可核對暫存的 Google 資料。
- 「抓取紀錄」可以切換月份。Places 次數來自本機逐次請求紀錄，按台灣時間分月。找到筆數按有請求的批次起始月加總，跨批可能重複，也可能包含該批讀取的快取。已存家數按批次起始月以本機門市 ID 去重，含匯入、更新與補查。AI 派發次數從新版開始按派發月記錄，包含未成功任務，無法換算模型額度。
- 只在你手動查詢、掃描、更新或抓菜單後排入補查。單純開頁不會觸發。已登入的工作程式連線後，新安裝預設允許複核及補查，既有安裝沿用原複核開關。可在「抓取紀錄 → AI 自動補查」停用，關閉會取消待處理工作，已送出的請求可能仍消耗額度。手動「複核已存價格」另行處理已存菜單，可能一次涵蓋多家。
- 有數字的菜單先做單人餐費複核。補查先找沒查過的，再依缺價、距公司遠近排序，預設每批搜尋最多 10 家，可調 1 至 30 家。每家一次搜尋任務，最多打開八個公開網頁，標題有店名且內文門牌相符才採用（標題沒寫「某某店」也可以，由門牌判斷），再用一次判讀任務讀文字與圖片。菜單複核獨立計數。送出資料包含店名、地址、菜單、相關來源與候選圖片。查無結果且資料沒變的門市，30 天內略過自動重查，單店按鈕可再試。
- 先找同址到店資料，只有平台的價格標為外送。保存估算區間、品項、來源年份或查閱年與網址。沒有可驗證資料就留空。新店另需公開來源可核對的定位。照片限原文內的圖片，禁止用影片補查。AI 可能辨識錯誤，可在來源版本核對，個人編輯優先。
- 未連線、未登入或關閉時跳過，不會在登入後自動補跑。登入檢查無法預測額度及模型是否可用。模型執行失敗會保留一般抓取結果，暫停 AI 5 分鐘。服務重啟不會重播未完成的 AI 工作。

#### 選一種 AI 連線方式

已登入 `claude` 或 `codex` 時，執行下面這行會排入一批（預設 10 家）缺菜單、照片或餐費的店，做完就結束。每家會印出找到幾個網頁、為什麼不能用，也記在資料表 `ai_tasks.note`。地圖上只有座標的店會先找門牌（`app/doorplate.py`）：從 OpenStreetMap 查出 45 公尺內的路，只採用公開網頁上寫著這些路、行政區相符，且和同一條路上已知門牌對得起來的地址，找到後同一批接著補菜單。每週更新不會做這件事。

```powershell
python price_review_worker.py --once
```

1. 在 Docker 內使用 AI，執行以下指令。首次登入需在自己的裝置完成 Codex 授權，登入保留在該主機的獨立 volume。若無法使用裝置授權，可改用主機方式。

```sh
docker compose --profile ai up -d --build
docker compose exec ai codex login --device-auth
docker compose exec ai codex login status
```

2. 或只啟動一般 Docker 服務，再使用已登入 Codex CLI 的主機。Windows 執行 `./start-price-review.ps1`，Linux 或 macOS 在專案目錄用 Python 3.11 以上執行 `python3 price_review_worker.py`。主機程式透過本機 8002 埠連線。Windows 重新登入後需再次啟動，直接執行 `start.ps1` 會一起啟動。

同一個服務只啟動一個 AI 工作程式。預設 Docker 指令不安裝 AI 容器。人工深查流程另附於 `skills/food-finder-enrich/SKILL.md`，自動流程無需安裝 Skill。

### 操作細節

- 地圖點一下設定附近搜尋中心；定位需瀏覽器允許。選擇 300 公尺～2 公里後按「查附近」，單次最多 20 家。
- 在地圖按「畫一個區域」，依序點至少三個頂點，按「儲存範圍」命名。編輯時可拖頂點、拖邊線中點插入頂點，或右鍵點頂點移除。儲存新邊界會立即重篩記憶體中有座標的店家，含邊界上的店家。缺座標或待更新的舊 ID 不會當作新範圍內的結果。
- 區域掃描先用半徑 800 公尺六角格覆蓋，再以距離排序查詢；滿 20 家時，細分成四個覆蓋父圓外接正方形的小圓（約父半徑 0.707 倍），最小到 60 公尺。採保守細分而非以第 20 家距離推論完整性，可能比參考算法多花請求。
- 每輪預設最多 20 次，可調至 200 次；`.env` 可進一步降低硬上限。每個成功圓形都以 SQLite 交易保存去重 ID 與剩餘佇列。請求失敗保留原圓，可重新按掃描續傳。請求回傳後、寫入進度前若當機，重啟可能重查該圓；呼叫數在請求前記錄。
- 最小圓仍滿 20 家會記錄「密集圓可能漏店」。佇列清空只代表算法已完成，不代表 Google 資料完整或涵蓋所有店家。大量密集區可能需要多輪工作，沒有固定每平方公里請求數。
- 「更新 Google 資料」對缺少顯示資料的 ID 逐一呼叫 Details，也受單輪上限限制；可多次按下接續。未過期記憶體資料不重查。停業或失效 ID 將顯示 API 錯誤；可重新掃描區域建立新清單。
- 篩選店名／地址、最低評分、最低評論數及分類，支援貝氏綜合推薦、評分、評論數、距離排序。分類依 Google types 推估，並非每一種小吃或茶飲都有獨立類型。
- 「今天吃什麼」只從目前篩選結果按綜合推薦排序的前半段隨機選取。貝氏先驗固定為 4.1 分、50 則，方便理解並避免少量滿分店壟斷。
- 「我的區域」可匯入／匯出 GeoJSON Polygon（單一外環；座標為 `[經度, 緯度]`）；支援 Feature 或僅含一個 Polygon 的 FeatureCollection。也可直接匯入 trace_houses 的 search_area.json，依序讀取 polygon 中的 {lat, lng}。匯入的是邊界，enabled 與 include_unknown_geo 是來源專案的查詢設定。

## 資料保存

SQLite 分開保存本機來源版本和 Google 探索紀錄。探索紀錄保留圈選邊界、掃描佇列、Place ID 和用量。**不永久存 Google 店名、地址、評分、評論數與營業資訊。** 顯示內容留在記憶體，預設 60 分鐘（`SESSION_MINUTES`，至多 120），到期或重啟後需主動更新；已顯示的頁面可能留著原資料，重新切換區域即可重新讀取。

Google 限制 Places 內容預先抓取與快取，Place ID 是明確例外，因此本工具的區域掃描為使用者主動啟動的探索，不能承諾「抓完永久離線瀏覽」。服務適用條款仍以你的 Google 合約為準：

- [Nearby Search (New)](https://developers.google.com/maps/documentation/places/web-service/nearby-search)
- [Places 政策與標示要求](https://developers.google.com/maps/documentation/places/web-service/policies)
- [Google Maps Platform 服務特定條款](https://cloud.google.com/maps-platform/terms/maps-service-terms)

真實結果只在 Google 地圖顯示標記；使用 OpenStreetMap 圈選時，可在列表瀏覽 Google 店家結果或匯入區域。結果保留 API 第三方 attribution；未取得營業狀態時顯示「時間未提供」。工具附本機使用條款／隱私頁。若要對外提供服務，需補充正式公開條款、營運者資訊、存取控制及適用合約確認。

## Docker

本機店家清單預設每頁 20 家。卡片先顯示到店餐點，外送價與平台評分在「外送價格與菜單」內。照片保存在 SQLite，來源連結可從卡片查看。

點店家卡片的「抓取菜單」會重新讀取來源、核對圖片並新增版本。開頁和翻頁只讀本機。手動「查附近」、區域掃描及更新已存店家也會執行菜單查找，Places 請求仍受原本的上限控制。官網的結構化資料若能核對店名與門市地址，可收錄菜單圖、餐點與其中明列的價格或評分。缺乏證據或來源讀取失敗時，保留已存版本。

每家店核對過的菜單頁保存在 SQLite 的 `menu_sources`。可用 `PUT /api/catalog/{id}/menu-source` 設定 `url`（HTTPS），指定食記時可另外填 `label`（出處）、`title_key`（頁面標題應包含的文字）和 `selector`（只選取該店菜單圖片的 CSS 條件）。設定來源本身不會抓取，之後同一套程式會重新解析該頁。

將新的非 Google 來源資料送到 `PATCH /api/catalog/{id}/source`，每次成功匯入會新增一個完整版本。相同內容再次匯入也會留下紀錄。省略的欄位沿用上一版。個人編輯只影響改過的欄位，其餘欄位跟隨最新來源。在「編輯 → 對照來源與歷史版本」可查看舊資料，或勾選欄位再儲存，讓它重新跟隨來源。升級前已有的來源資料作為第一版。開啟清單與版本紀錄只讀本機資料。

```powershell
docker compose up --build -d
```

Compose 使用命名 volume 保存資料，只對本機開放 8002 埠。可不建立 `.env` 直接使用示範模式（需支援 `env_file.required` 的新版 Docker Compose）。

## 測試

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
```

測試用 mock API，涵蓋幾何覆蓋、密集區細分、去重與區域裁切、請求上限、失敗續傳、SQLite 不保存店家內容、跨來源操作限制。無需金鑰，不會送出付費請求。

## 程式分工

- `app/places.py`：Google Nearby / Details、虛構示範來源、短期記憶體資料。
- `app/scanner.py`：可暫停背景工作、上限、續傳。
- `app/doorplate.py`：替只有座標的店找門牌，並和附近的店互相核對。
- `app/geo.py`：台灣鄰里尺度投影、多邊形、六角格與細分。
- `app/store.py`：SQLite 交易、ID、區域、用量。
- `app/main.py`：本機 API、輸入驗證與網頁路由。
- `app/templates/`、`app/static/`：響應式介面，中文寫在原始碼裡，英文對照在 `i18n.en.js`。
