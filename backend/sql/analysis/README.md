# 五項分析查詢（報告 §4.2.3）

這五項唯讀分析供系統管理員及資料分析師執行。第 1 至 4 項使用 PostgreSQL，第 5 項從 MongoDB 彙總行為事件，再用 PostgreSQL 歸屬到證券。

| 項目 | 查詢 | 執行後的輸出與用途 |
| --- | --- | --- |
| 1. 委託量與成交率 | [PostgreSQL](a1_security_fill_rate.sql) | 列出委託量最高的 50 檔、已成交筆數、成交股數及成交率。管理員可以從中挑出委託量大且成交率低的證券，檢查價格提示或撮合規則。成交率為已成交 ÷（已成交＋已失效）。 |
| 2. 日均成交量成長 | [PostgreSQL](a2_weekly_volume_growth.sql) | 以最新行情日期為最後一天，比較最近七天和前七天的日均成交量。各時段只平均有行情的交易日。列出日均成交量成長率最高的十檔，供調整首頁行情選股。 |
| 3. 各類別持股市值 | [PostgreSQL](a3_category_concentration.sql) | 將目前持股乘以個別證券最新收盤價，按普通股、ETF、債券 ETF 彙總市值與占比。另列出每類缺報價的持股檔數，協助管理員判讀估值涵蓋程度與監控重點。 |
| 4. 委託送出時段 | [PostgreSQL](a4_order_time_distribution.sql) | 以台北時間的實際送出時間搭配交易日曆，列出盤前、盤中、收盤至結算、15:00 後及休市日的委託量、下單人數與占比，供安排維護時段。 |
| 5. 證券關心次數 | [MongoDB aggregation](../../scripts/security_interest.py) · [PostgreSQL](a5_security_interest.sql) | 加總每檔證券的搜尋次數及個股瀏覽次數，預設列出最近七天前 20 檔。管理員可以用來挑選值得放在首頁或補充資訊的標的。 |

## 證券關心次數的計算口徑

- `view_security` 依事件的 `security_id` 歸屬。單一報價 API 每記錄一筆就算一次。
- `search` 依事件的 `query` 歸屬。先比對完整證券代號，再比對完整名稱，最後接受唯一符合的代號開頭或名稱片段。有多個同等符合的候選或找不到證券時，該事件不分配給任何一檔。
- 關心次數是近似的事件計數。同一人重複搜尋、重複瀏覽，以及先搜尋再點入同一檔，都逐筆計入。首頁 Top 10 與批次報價畫面本身沒有曝光事件。

## 執行方式

在 `backend/` 下，使用專案的 PostgreSQL 連線資訊執行第 1 至 4 項。第 1 與第 4 項預設涵蓋包含今天在內的最近 30 個台北日曆日，可修改各 SQL 開頭的 `end_date` 重跑歷史區間。第 2 項會隨行情資料更新，第 3 項使用目前持股。

```sh
psql -h localhost -U iminvestor -d iminvestor -v ON_ERROR_STOP=1 \
  -f sql/analysis/a1_security_fill_rate.sql \
  -f sql/analysis/a2_weekly_volume_growth.sql \
  -f sql/analysis/a3_category_concentration.sql \
  -f sql/analysis/a4_order_time_distribution.sql
```

啟動 MongoDB 後，第 5 項讀取專案的 `MONGO_URL`、`MONGO_DB` 與 `DATABASE_URL`，並以 CSV 輸出結果。

```sh
.venv/bin/python -m scripts.security_interest --days 7 --limit 20
```

第 1 和第 4 項需要委託資料，第 3 項需要持股資料，第 5 項需要統計區間內的搜尋或瀏覽事件。
