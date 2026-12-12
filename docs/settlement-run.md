# 每日結算狀態 `settlement_run`

`settlement_run` 保存行情匯入與結算的最新狀態。排程用它找出需要補跑的交易日，後端用它判斷結算是否完成，管理員可在「每日自動結算紀錄」查詢。

## PostgreSQL schema

以下定義與 [建表 SQL](../backend/sql/00_schema.sql) 一致。

```sql
CREATE TABLE settlement_run (
    trade_date      date          PRIMARY KEY
                    REFERENCES trading_calendar (calendar_date) ON DELETE RESTRICT ON UPDATE CASCADE,
    status          varchar(10)   NOT NULL CHECK (status IN ('執行中', '完成', '失敗')),
    started_at      timestamp     NOT NULL,
    finished_at     timestamp,
    price_rows      integer       NOT NULL DEFAULT 0,
    filled_count    integer       NOT NULL DEFAULT 0,
    expired_count   integer       NOT NULL DEFAULT 0,
    message         text
);
```

## 資料字典

| 欄位 | 型別 | 可為 `NULL` | 預設值 | 用途與值域 |
|---|---|---|---|---|
| `trade_date` | `date` | 否 | — | 結算歸屬的交易日。主鍵，同時參照 `trading_calendar.calendar_date`。 |
| `status` | `varchar(10)` | 否 | — | 結算進度，允許值為 `執行中`、`完成`、`失敗`。 |
| `started_at` | `timestamp` | 否 | — | 最近一次嘗試的開始時間，使用台北時間。 |
| `finished_at` | `timestamp` | 是 | — | 最近一次嘗試的結束時間，使用台北時間。開始補跑時清除，該次執行結束時填入。 |
| `price_rows` | `integer` | 否 | `0` | 排程記錄的當日 `daily_price` 行情筆數，程式寫入非負整數。 |
| `filled_count` | `integer` | 否 | `0` | 當日歸屬委託中狀態為「已成交」的筆數，程式寫入非負整數。 |
| `expired_count` | `integer` | 否 | `0` | 當日歸屬委託中狀態為「已失效」的筆數，程式寫入非負整數。 |
| `message` | `text` | 是 | — | 匯入或結算失敗的訊息。完成時為 `NULL`。 |

開始、結束時間皆為未附時區的 `timestamp`，程式以 `Asia/Taipei` 寫入。隔天補跑仍使用原本的 `trade_date`，更新同一筆紀錄的狀態與時間。

## ERD

```mermaid
erDiagram
    trading_calendar ||--o| settlement_run : records
    trading_calendar {
        date calendar_date PK
        boolean is_trading_day
    }
    settlement_run {
        date trade_date PK, FK
        varchar status
        timestamp started_at
        timestamp finished_at
        integer price_rows
        integer filled_count
        integer expired_count
        text message
    }
```

每筆結算紀錄對應一個日曆日期。每個日曆日期有零筆或一筆結算紀錄。已有結算紀錄的日期受外鍵保護，更新日曆主鍵時會同步更新 `trade_date`。`price_rows`、`filled_count` 和 `expired_count` 是筆數統計。
