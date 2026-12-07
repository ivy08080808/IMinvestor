# 委託失效原因

本規格以 `feat/B-C-trading` 的交易核心為基礎。

## 2.2 Relational Database Schema

在 `ORDERS` 新增 `Expiry_reason`。此欄記錄委託在結算時確定的失效原因，每筆委託記一個原因。

```text
ORDERS (Order_id, User_id, Security_id, Side, Price, Quantity,
        Submit_time, Belong_date, Status, Expiry_reason, Order_uid)
```

- 主鍵為 `Order_id`，`Order_uid` 為使用者及 API 使用的唯一委託編號。
- `User_id` 參照 `ACCOUNT(User_id)`，`Security_id` 參照 `SECURITY(Security_id)`，`Belong_date` 參照 `TRADING_CALENDAR(Calendar_date)`。三個外鍵的刪除規則均為 `RESTRICT`，更新規則均為 `CASCADE`。

## 2.3 資料字典

| 欄位 | 意義 | 資料型別 | 鍵與限制 | 值域 |
|---|---|---|---|---|
| `Order_id` | 委託代號 | `bigserial` | PK，由系統產生 | 唯一委託代號 |
| `Order_uid` | 對外委託編號 | `uuid` | `UNIQUE`、`NOT NULL`，預設 `gen_random_uuid()` | 隨機 UUID v4 |
| `User_id` | 委託人 | `bigint` | FK、`NOT NULL` | 存在於 `ACCOUNT` 的使用者代號 |
| `Security_id` | 委託標的 | `varchar(10)` | FK、`NOT NULL` | 存在於 `SECURITY` 的證券代號 |
| `Side` | 買賣別 | `varchar(2)` | `NOT NULL` | `買`、`賣` |
| `Price` | 委託價 | `numeric(10,2)` | `NOT NULL` | 大於 0，最多兩位小數。接受委託時另由後端檢查參考價的 ±10% 區間 |
| `Quantity` | 委託股數 | `bigint` | `NOT NULL` | 正整數，單位為股 |
| `Submit_time` | 委託送出時間 | `timestamp` | `NOT NULL` | 台北時間 |
| `Belong_date` | 歸屬交易日 | `date` | FK、`NOT NULL` | 存在於 `TRADING_CALENDAR` 的日期，交易日規則由後端檢查 |
| `Status` | 委託狀態 | `varchar(10)` | `NOT NULL`，預設 `待成交` | `待成交`、`已成交`、`已取消`、`已失效` |
| `Expiry_reason` | 結算時確定的失效原因 | `text` | 可為 `NULL`，預設 `NULL`，由 `CHECK` 限制代碼和對應狀態 | `NULL` 或下列五個代碼 |

### 失效原因值域

| 代碼 | 判定條件 | 頁面顯示 |
|---|---|---|
| `ACCOUNT_FROZEN` | 結算當時帳戶為凍結 | 結算時帳戶已凍結 |
| `SECURITY_DISABLED` | 結算當時該證券為停用 | 結算時證券已停用 |
| `NO_DAILY_PRICE` | 當日市場行情已匯入，但該證券當日無行情 | 該證券當日無行情 |
| `PRICE_NOT_MET` | 買價小於或等於當日最低價，或賣價大於或等於當日最高價 | 買價未高於當日最低價，或賣價未低於當日最高價，依買賣別顯示 |
| `SETTLEMENT_ERROR` | 單筆結算發生例外並回滾，後端隨後成功將該筆委託結束為失效 | 結算處理失敗 |

業務判定依序檢查帳戶、證券、個股行情、委託價，記錄第一個符合的原因。整日行情匯入失敗時，該日委託維持待成交，由排程重試。

待成交、已成交、已取消的原因一律為 `NULL`。新增欄位前就已失效的委託可保留 `NULL`，代表當時的原因未記錄。新版結算每次把委託改為「已失效」時，都須寫入原因。

## 2.4 正規化分析

新增的函數相依為 `Order_id → Expiry_reason`。`Status` 只限制哪種狀態可以有原因。已失效的委託可能有不同原因，所以 `Status` 無法決定具體原因。`Order_id` 仍是主鍵，`Order_uid` 是另一個候選鍵。原有的正規化結論維持。

## 資料庫遷移

新安裝時，在 `backend/sql/00_schema.sql` 的 `orders` 定義納入新欄位及限制。現有資料庫執行 [增量遷移](../backend/sql/migrations/0001_order_expiry_reason.sql)，保留現有資料列。下列 SQL 說明欄位與限制。

```sql
ALTER TABLE orders
    ADD COLUMN expiry_reason text,
    ADD CONSTRAINT orders_expiry_reason_check CHECK (
        expiry_reason IS NULL
        OR (
            status = '已失效'
            AND expiry_reason IN (
                'ACCOUNT_FROZEN', 'SECURITY_DISABLED', 'NO_DAILY_PRICE',
                'PRICE_NOT_MET', 'SETTLEMENT_ERROR'
            )
        )
    );
```

## 結算、API 與介面

- 在現有單筆結算交易中鎖定待成交委託、釋放凍結資金或股數，再一起更新狀態和 `expiry_reason`。如果備援交易也失敗，委託維持待成交，由排程重試。
- `OrderOut` 新增 `expiry_reason`，回傳上一節的代碼或 JSON `null`。委託清單的「狀態」右側新增「失效原因」。舊失效單顯示「未記錄原因」，其餘無失效原因的狀態顯示 `—`。
- 驗收涵蓋五種原因、價格等於高低點、凍結帳戶事後解凍仍保留原因、取消與結算同時發生、整日匯入失敗，以及舊紀錄套用遷移後仍可查詢。
