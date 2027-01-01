# 巷口 Food Finder

[![Tests](https://github.com/allweis4u/food-finder/actions/workflows/tests.yml/badge.svg)](https://github.com/allweis4u/food-finder/actions/workflows/tests.yml)

[English](README.md)

問「300 公尺內有什麼 150 元以內的麵」，由模型決定要查什麼，再由一般程式核對過才顯示答案。

- **有限制的 Agent**：只有三個唯讀工具，也能用 MCP 接到其他 AI。模型不能上網、讀檔或執行指令。
- **答案會核對**：推薦了沒查過的店，或寫了資料裡沒有的金額，就退回重寫；兩次都不對就不顯示文字。
- **有評測**：35 題用固定規則計分，其中 18 題是開發時沒看過的保留題，第一次跑全數通過。[結果和限制](#評測)

這是在公司附近找午餐的本機網站，用 Python、FastAPI、SQLite 和原生 JavaScript 寫成。

![問助理：查了什麼、結論和兩家店](docs/assistant.png)

![查詢結果](docs/results.png)

![在地圖上圈選區域](docs/area-map.png)

截圖裡的店家和評分都是虛構的，地圖是預設的範例區域（台中勤美附近）。

## 一個答案怎麼產生

```mermaid
flowchart TD
    Q[問題] --> M[模型決定要查什麼]
    M -->|search_shops、get_shop、catalog_overview| S[網站執行工具，並記下查到的結果]
    S --> M
    M --> A[寫出答案]
    A --> C{店家和金額<br>都在查到的結果裡？}
    C -->|是| OK[顯示答案，店家卡片直接取自資料庫]
    C -->|否，第一次| M
    C -->|否，第二次| D[不顯示文字，只列店家資料]
```

- **工具在網站上執行**，所以網站知道這一題查到哪些店、哪些金額，才有辦法核對。
- **店名、價格和距離取自資料庫**，不用模型寫的。
- **預算看的是你問的那道菜**：有 40 元白飯和 200 元麵的店，不算「100 元以內的麵」。

反覆呼叫工具的流程由 Claude Code 執行；工具、MCP 介面、排隊、答案核對和評測在這個專案裡。

## 評測

25 家虛構店家、35 題，用固定規則判分，不請另一個模型當裁判。

| 模型 | 開發題 | 保留題，第一次跑 | 時間中位數 |
|---|---|---|---|
| Claude Sonnet 5.6（預設） | 17/17 | 18/18 | 6 秒 |
| Claude Haiku 5.5 | 15/16 | 18/18 | 5–6 秒 |

題目和店家出自同一個人，數量也少，滿分只代表基本功能可靠。只核對店家和金額，「比較特別」這類描述是模型的看法。
用真實清單試用時，還發現評測沒抓到的問題：它會推薦 5 公里外的店，所以改成預設只查圈選的區域。
做法、限制和重跑方式見 [evals/README.md](evals/README.md)。

## 用 AI 補菜單價格

午餐價格多半在菜單照片和食記裡，爬蟲抓不到。模型讀得懂，但會看錯數字或認錯分店，所以模型只負責提出，由程式決定要不要存：

1. **找**：模型替一家店找出最多八個網址。
2. **抓**：程式自己下載。標題要有店名，內文的縣市、路名和門牌要相符，不然就不採用。
3. **讀**：模型讀抓下來的文字和圖片，這時不能上網，也不能執行指令。
4. **核對**：文字裡的價格，要和菜名一起出現在那一頁；照片裡的價格會連到原圖，方便人工比對。
5. **留紀錄**：每次存成新版本並附來源。手動修改的優先。

已知限制：照片裡的數字看錯，程式抓不出來，這一段也還沒有量過正確率。

## 執行

需要 Docker。不用任何金鑰，沒設定時會用虛構店家示範：

```sh
docker compose up -d --build
```

打開 http://127.0.0.1:8002 。助理要另外在自己的電腦執行，需裝好並登入 [Claude Code](https://code.claude.com/docs/zh-TW/overview)：

```sh
python assistant_worker.py
```

它查的是你存的店家清單，剛裝好時是空的。想用虛構店家試，照 [evals/README.md](evals/README.md) 的重跑步驟。
Google 地圖金鑰、每週更新和各種操作見[使用手冊](docs/guide.zh-TW.md)。

## 測試

```sh
pip install -r requirements-dev.txt
python -m pytest -q
```

使用模擬的 API，不需要金鑰，也不會送出付費請求。

## 從哪裡看起

| 檔案 | 內容 |
|---|---|
| `app/assistant.py`、`app/tools.py` | 答案核對和查詢工具 |
| `assistant_worker.py`、`food_mcp.py` | 呼叫模型、MCP 介面 |
| `evals/` | 虛構店家、題目和計分程式 |
| `app/evidence.py` | 下載來源，核對模型讀到的價格 |
| `app/doorplate.py` | 找門牌，並和附近的店互相核對 |
| `app/scanner.py`、`app/geo.py` | 把圈選的區域切成小圓來查，可以中斷續跑 |

## 怎麼做的

以 AI 程式工具（Claude Code）協作完成。

## 授權

[MIT](LICENSE)。`app/static/vendor/leaflet/` 裡的 Leaflet 使用它自己的 BSD 2-Clause 授權。
