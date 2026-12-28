# 助理評測

題目和店家都是虛構的（`seed.py` 25 家），可以公開，任何人都能重跑。判分用固定規則，不請模型當裁判。

| 模型（effort low） | 開發題 | 保留題，第一次跑 | 保留題，最後版本 | 中位數 | 等值 API 費用／題 |
|---|---|---|---|---|---|
| claude-sonnet-5-6（預設） | 17/17 | 18/18 | 18/18 | 6 秒 | 約 $0.01 |
| claude-haiku-5-5 | 15/16 | 18/18 | 未跑 | 5–6 秒 | 約 $0.001 |

2026-12-27 的結果，每題只跑一次。

提示詞改成「用提問的語言回答」後，2026-12-28 用 sonnet 重跑：開發題 17/17、保留題 18/18，中位數 7 秒。題目都是中文，英文提問沒有評測。

看這些數字時要知道：

- 題目和店家出自同一個人，店家也只有 25 家，滿分代表基本功能可靠，不代表什麼問題都答得好。
- 保留題第一次跑完後，用真實清單試用發現會推薦 5 公里外的店，因此改成預設只查圈選區域。「最後版本」是改完的複查，不能再算沒看過的題目。
- 開發題的判分規則改過兩條：答「沒查到」和「不能當真」原本被判錯。Haiku 沒過的那題也是有提醒「不能當作事實」，但規則沒收這個說法。

題目涵蓋預算、距離、排除食材、追問、清單沒有的東西、沒有的欄位（評分、排隊、刷卡）、離題要求、圈選區域外的店，以及菜單裡混進指示。

## 重跑

評測網站不要放真實資料或金鑰：

```powershell
docker build -t food-assistant-dev .
docker run -d --rm --name food-assistant-eval -p 127.0.0.1:18002:8002 -e DATABASE_PATH=/tmp/e.sqlite3 -e WEEKLY_UPDATE=false -v ${PWD}/evals:/app/evals:ro food-assistant-dev sh -c "python evals/seed.py /tmp/e.sqlite3 && exec uvicorn app.main:app --host 0.0.0.0 --port 8002"
python evals/run.py dev --api http://127.0.0.1:18002
docker stop food-assistant-eval
```

換模型用環境變數 `FOOD_ASSISTANT_MODEL`、`FOOD_ASSISTANT_EFFORT`。
