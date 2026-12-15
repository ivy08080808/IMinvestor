# IMinvestor 股票模擬交易平台

資料庫管理（115-1）第 10 組期末專案。以臺灣證券交易所（TWSE）每日真實行情為基礎的模擬下單平台：
使用者以虛擬資金 1,000,000 元限價下單，**系統於每個交易日 15:00 截止後自動匯入行情並結算**。

- 關聯式資料庫：PostgreSQL（10 張表，交易資料）
- NoSQL：MongoDB（使用者行為紀錄：搜尋、瀏覽、登入）
- 後端：Python 3.9+、FastAPI、psycopg 3（手寫 SQL）、APScheduler
- 前端：Vue 3（CDN，免建置），透過 REST API 與後端溝通

文件：[實作計畫書](IMPLEMENTATION_PLAN.md)｜[API 規格](docs/API.md)｜[開發約定](docs/CONVENTIONS.md)｜[分工](docs/TASKS.md)

## 專案結構

```
backend/
  app/            FastAPI：config, db, clock, market, fees, security, schemas, jobs, scheduler
    routers/      HTTP 端點（auth, market, quotes, watchlist, orders, admin）
    services/     業務邏輯與 SQL（每個檔案有負責模組）
  crawler/        TWSE 爬蟲（證券清單、每日行情、休市日）
  sql/            00_schema / 01_triggers / 02_indexes / 03_seed / analysis/
  scripts/        init_db, init_mongo, backfill, gen_synthetic, benchmark_index
  tests/
frontend/         index.html + js/（Vue 3 ES modules）+ css/
docs/             API 規格、開發約定、分工
backup/           資料庫備份（pg_dump / mongodump）
```

## 助教驗收（使用雲端資料庫）

網站和 API 在驗收電腦上啟動。FastAPI 依專案根目錄的 `.env` 連到 Neon PostgreSQL 和 MongoDB Atlas。GitHub 提供程式碼和本機設定範例，雲端連線字串與驗收帳密由組員另外提供。

### 1. 設定連線

在專案根目錄執行以下指令。如果已經有 `.env`，請直接編輯原檔。

```bash
cp -n .env.example .env
```

在 `.env` 內填入組員提供的 Neon 與 Atlas 連線字串，並停用這台電腦的自動排程。

```dotenv
DATABASE_URL=<Neon PostgreSQL 連線字串>
MONGO_URL=<MongoDB Atlas 連線字串>
MONGO_DB=iminvestor
SCHEDULER_ENABLED=0
JWT_SECRET=<這台電腦專用的隨機字串>
```

可用 `python3 -c 'import secrets; print(secrets.token_urlsafe(48))'` 產生 `JWT_SECRET`。`.env` 已列在 `.gitignore` 中。

### 2. 啟動網站與 API

在第一個終端機，從專案根目錄啟動後端。

```bash
python3 -m venv backend/.venv
backend/.venv/bin/python -m pip install -r backend/requirements.txt
cd backend
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

在第二個終端機，從專案根目錄啟動前端。

```bash
python3 -m http.server 5173 --bind 127.0.0.1 --directory frontend
```

打開 <http://localhost:5173>，用組員提供的驗收帳號登入。可先開「行情」查詢 `2330`，再依帳號權限驗收使用者功能或管理員的「統計」。使用網站註冊、下單等操作會寫入這套共用的雲端資料庫。

雲端資料庫已建好。請跳過下方本機安裝流程的 `init_db`、`backfill` 和 `pytest`。`init_db` 會重建資料表，`pytest` 請在隔離的測試資料庫執行。

## 本機開發安裝

### 1. 需求

- PostgreSQL 16 以上（本機 `localhost:5432`）
- Python 3.9 以上
- MongoDB 7 以上（`localhost:27017`；沒有也能啟動，只是不會記錄行為資料）
- 能連上網路（爬蟲與前端 Vue CDN）

### 2. 建立資料庫帳號（只需一次）

以 PostgreSQL 超級使用者執行（會詢問 postgres 的密碼）：

```bash
psql -h localhost -U postgres -d postgres -c "CREATE ROLE iminvestor LOGIN PASSWORD 'iminvestor_dev' CREATEDB;" -c "CREATE DATABASE iminvestor OWNER iminvestor;"
```

> macOS 以 EDB 安裝程式安裝時，`psql` 位於 `/Library/PostgreSQL/18/bin/psql`。
> `iminvestor_dev` 是本機開發用密碼，與 `.env.example` 一致。

### 3. 後端

```bash
cp .env.example .env
```

```bash
cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

```bash
cd backend && .venv/bin/python -m scripts.init_db
```

```bash
cd backend && .venv/bin/python -m scripts.backfill --from 2026-01-01
```

```bash
cd backend && .venv/bin/uvicorn app.main:app --port 8000
```

- `init_db` 會**重建所有資料表**並建立預設 Admin（帳密見 `.env` 的 `ADMIN_USERNAME` / `ADMIN_PASSWORD`）。
- `backfill` 只在安裝時執行一次。雲端 GitHub Actions 預定於平日 15:05–17:35 每 30 分鐘檢查需匯入或補結算的交易日。本機開啟排程時，會在啟動及每 5 分鐘檢查。當日已有行情時，重試會沿用資料庫中的行情。
- API 文件：<http://localhost:8000/docs>

### 4. 前端

```bash
cd frontend && python3 -m http.server 5173
```

開啟 <http://localhost:5173>。登入狀態以分頁為單位，重新整理會保留該分頁的帳號。要測試多帳號或併行操作，可開兩個分頁各自登入。從共用登入狀態的舊版更新時，各分頁需要重新登入。

### 5. 測試

```bash
cd backend && .venv/bin/python -m pytest
```

## 更新既有資料庫

備份資料庫並暫停連到此資料庫的下單、撤單和結算服務。以 `orders`、`trade` 所有者在專案根目錄執行增量遷移，再啟動同一版本的後端、前端和排程。

```bash
psql -h localhost -U iminvestor -d iminvestor -v ON_ERROR_STOP=1 \
  -f backend/sql/migrations/0001_order_expiry_reason.sql \
  -f backend/sql/migrations/0003_trading_uuid_keys.sql
```

遷移可以重複執行，保留帳號、交易及既有委託 UUID。新版以 `orders.order_uid` 為委託主鍵，以 `trade.trade_uid` 為成交主鍵，`trade.order_uid` 則指回原委託。新安裝的 `init_db` 已包含新版 schema。[API 資料字典](docs/API.md)

所有 API 與排程都已更新後，由舊結算紀錄表的所有者執行 `backend/sql/migrations/0004_drop_settlement_run.sql`。這一步會刪除舊排程紀錄，委託、成交和行情資料仍由原表保存。

## 使用說明（簡短示例）

1. 註冊帳號後登入，即可使用 1,000,000 元虛擬資金。
2. 「行情」首頁顯示最新匯入交易日的成交量前 10 名。搜尋 `2330` 可進入個股頁，查看最新與歷史行情（開盤、最高、最低、收盤、成交量）；**漲跌以昨收（參考價，前一交易日收盤價）為基準**。
3. 在下單面板輸入價格（需在參考價 ±10% 內，參考價＝歸屬日前一交易日收盤價）與股數 → 送出。頂部狀態列顯示這筆委託的**歸屬交易日**。
4. 歸屬日 15:00，系統自動匯入當日行情並結算：買單「委託價 > 當日最低價」、賣單「委託價 < 當日最高價」即成交。
5. 「庫存」查看未實現損益與總資產；「委託」「成交／資金」查看明細。
6. Admin 登入後可管理證券、交易日曆、凍結帳戶、查看全站統計與「逾時委託」。歸屬日台北時間 17:00 後仍待成交的委託按日列出，點選日期可查明細。

## 市場時間規則

| 台北時間（交易日） | 狀態 | 新委託歸屬 |
|---|---|---|
| 09:00 前 | 盤前 | 當日 |
| 09:00–13:30 | 盤中 | 當日 |
| 13:30–15:00 | 收盤 | 當日 |
| 15:00 起至結算完成 | 結算中 | 暫停下單 |
| 結算完成後 | 盤後 | 下一交易日 |
| 非交易日 | 休市 | 下一交易日 |

進入新的交易日後可送出當日委託。先前交易日若缺少行情或尚未完成結算，背景排程會繼續補跑。
