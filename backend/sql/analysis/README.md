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

## PostgreSQL 索引效能比較

Benchmark 對專案資料庫做唯讀取樣，在本機獨立的臨時 PostgreSQL 複製測量所需欄位。帳戶外鍵以臨時資料補齊。每次先暖機，再執行五次 `EXPLAIN (ANALYZE, BUFFERS)`，取 PostgreSQL 的執行時間中位數。共用緩衝頁欄位是存取頁數中位數，包含命中與讀取。

逐一量測索引時，每組只切換該組的次要索引。管理分析則比較六個次要索引全部建立前後。兩組均保留主鍵及唯一約束的索引。第 5 項使用同一份 MongoDB 彙總結果量測 PostgreSQL 歸屬查詢，計時從 SQL 執行開始。

在 `backend/` 執行下列指令即可重跑。若 `initdb`、`pg_ctl` 已可在終端找到，或已安裝至 `/Library/PostgreSQL/18/bin`，可省略 `--pg-bin`。

```sh
.venv/bin/python -m scripts.benchmark_index --pg-bin /Library/PostgreSQL/18/bin
```

### 2026-12-10 實測結果

MongoDB 最近七天搜尋與個股瀏覽事件共 57 筆。
量測時間（台北） 2026-12-10 13:43，量測用 PostgreSQL 18.6。
快照資料量 `security_category` 3 筆、`security` 1,345 筆、`trading_calendar` 730 筆、`daily_price` 293,785 筆、`orders` 10,030 筆、`holding` 4,272 筆。

### 逐一加上目標索引

| 查詢 | 索引前 ms | 索引後 ms | 加速倍數 | 共用緩衝頁（前 → 後） | 主要存取前 | 主要存取後 |
| --- | ---: | ---: | ---: | ---: | --- | --- |
| 查某日待成交委託（`idx_orders_pending_belong`） | 0.493 | 0.007 | 70.43× | 116 → 2 | Seq Scan orders | Index Scan idx_orders_pending_belong |
| 查個人最近 50 筆委託（`idx_orders_user_submit`） | 0.540 | 0.216 | 2.50× | 126 → 15 | Seq Scan orders; Seq Scan security | Bitmap Heap Scan orders; Bitmap Index Scan idx_orders_user_submit; Seq Scan security |
| 查單檔證券近 30 日委託量（`idx_orders_security`） | 0.476 | 0.007 | 68.00× | 116 → 3 | Seq Scan orders | Index Only Scan idx_orders_security |
| 查最近交易日全市場行情（`idx_daily_price_date`） | 8.202 | 0.175 | 46.87× | 2768 → 17 | Seq Scan daily_price | Index Scan idx_daily_price_date |
| 查下一個交易日（`idx_calendar_trading`） | 0.007 | 0.007 | 1.00× | 3 → 3 | Index Scan trading_calendar_pkey | Index Only Scan idx_calendar_trading |
| 依代號或名稱搜尋台積電（`idx_security_name_trgm`） | 0.284 | 0.279 | 1.02× | 11 → 11 | Seq Scan security; Seq Scan security_category | Seq Scan security; Seq Scan security_category |

### 五項管理分析的 PostgreSQL 查詢

| 查詢 | 索引前 ms | 索引後 ms | 加速倍數 | 共用緩衝頁（前 → 後） | 主要存取前 | 主要存取後 |
| --- | ---: | ---: | ---: | ---: | --- | --- |
| a1_security_fill_rate | 6.064 | 1.095 | 5.54× | 126 → 61 | Seq Scan orders; Seq Scan security | Bitmap Heap Scan orders; Bitmap Index Scan idx_orders_security; Seq Scan security |
| a2_weekly_volume_growth | 41.047 | 4.101 | 10.01× | 5536 → 148 | Seq Scan daily_price | Index Only Scan idx_daily_price_date; Bitmap Heap Scan daily_price; Bitmap Index Scan idx_daily_price_date |
| a3_category_concentration | 12.816 | 12.853 | 1.00× | 4991 → 4991 | Seq Scan holding; Seq Scan security; Seq Scan security_category; Index Scan daily_price_pkey | Seq Scan holding; Seq Scan security; Seq Scan security_category; Index Scan daily_price_pkey |
| a4_order_time_distribution | 5.790 | 0.952 | 6.08× | 120 → 45 | Seq Scan orders; Seq Scan trading_calendar | Index Only Scan idx_orders_user_submit; Seq Scan trading_calendar |
| a5_security_interest | 3.211 | 3.146 | 1.02× | 100 → 100 | Seq Scan security | Seq Scan security |

### 實測解讀

- 單日行情查詢從 8.202 ms 降到 0.175 ms，存取頁數從 2,768 降到 17；日均成交量成長分析也使用同一個交易日索引，從 41.047 ms 降到 4.101 ms。
- 待成交與單檔委託查詢分別從約 0.5 ms 降到 0.007 ms。相對倍數很高，單次節省約半毫秒。
- 下一交易日查詢原先就能使用交易日曆主鍵，兩組均為 0.007 ms。現有代號或名稱搜尋在 1,345 筆證券上維持全表掃描，兩組都只存取 11 頁。
- 持股市值查詢前後都使用 `daily_price` 的複合主鍵找最近收盤價，存取頁數相同。證券關心次數的 PostgreSQL 歸屬查詢前後均掃描證券表，存取頁數也相同。
