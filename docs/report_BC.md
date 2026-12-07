# 模組 B、C 的交易與帳務 SQL

以下 SQL 摘自服務程式。`%s` 與 `%(名稱)s` 由 psycopg 綁定參數，狀態值由 `app.constants` 提供，價格、金額與費用以 `Decimal` 計算。

## 限價下單

```sql
SELECT is_trading_day FROM trading_calendar WHERE calendar_date = %s FOR SHARE;
SELECT available_cash, status FROM account WHERE user_id = %s FOR UPDATE;

UPDATE account SET available_cash = available_cash - %s,
   frozen_cash = frozen_cash + %s WHERE user_id = %s;

INSERT INTO orders (user_id, security_id, side, price, quantity,
                    submit_time, belong_date, status)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
RETURNING order_uid AS order_id, security_id, side, price, quantity, submit_time, belong_date, status;
```

市場時鐘先決定歸屬日，服務取得日期共享鎖，再鎖定帳戶。通過帳戶狀態、證券狀態及昨收 ±10% 區間檢查後，買單把委託金額與手續費移至凍結現金。賣單在同一個交易內用 `FOR UPDATE` 鎖持股列，確認可賣股數後增加 `frozen_quantity`。委託與凍結一起提交，任一步失敗就完整回復。

## 取消委託

```sql
SELECT o.order_uid AS order_id, o.security_id, s.security_name, o.side, o.price,
       o.quantity, o.submit_time, o.belong_date, o.status
FROM orders o JOIN security s USING (security_id)
WHERE o.order_uid = %s AND o.user_id = %s FOR UPDATE OF o;

UPDATE holding SET frozen_quantity = frozen_quantity - %s, updated_at = %s
WHERE user_id = %s AND security_id = %s;

UPDATE orders SET status = %s WHERE order_uid = %s;
```

先鎖該使用者的委託列，確認仍待成交，才在同一交易釋放凍結與更新狀態。賣單執行上列持股更新，買單把凍結現金移回可用現金。帳戶凍結後仍可取消。

## 單筆結算

```sql
SELECT order_id FROM orders WHERE belong_date = %s AND status = %s ORDER BY order_id;

SELECT order_id, user_id, security_id, side, price, quantity, status
FROM orders WHERE order_id = %s FOR UPDATE;
SELECT status FROM account WHERE user_id = %s FOR UPDATE;
SELECT high_price, low_price FROM daily_price WHERE security_id = %s AND trade_date = %s;

INSERT INTO holding (user_id, security_id, updated_at) VALUES (%s, %s, %s)
ON CONFLICT (user_id, security_id) DO NOTHING;
SELECT quantity, average_cost FROM holding
WHERE user_id = %s AND security_id = %s FOR UPDATE;
INSERT INTO trade (order_id, realized_profit, trade_time) VALUES (%s, %s, %s);
UPDATE orders SET status = %s WHERE order_id = %s;
```

排程匯入行情後列舉待成交委託，每筆各開一個交易。買價必須嚴格高於當日最低價，賣價必須嚴格低於最高價，成交採委託價格及全數股量。買進扣除凍結現金，建立或更新持股並重算移動平均成本。賣出以原平均成本計算實現損益，同步扣除股數與凍結股數，再將扣除手續費及交易稅的淨額加到可用現金。凍結帳戶、停用證券、缺少該股當日行情或未符合成交條件時，失效並釋放凍結。若該筆交易發生例外，先完整回復，再另開交易重新鎖定委託，若仍待成交則嘗試失效。若仍有待成交委託，既有排程會重試該日。

## 庫存損益

```sql
SELECT h.security_id, s.security_name, h.quantity, h.frozen_quantity, h.average_cost,
       c.tax_rate, p.close_price AS current_price, p.prev_close
FROM holding h
JOIN security s USING (security_id)
JOIN security_category c USING (category_id)
LEFT JOIN LATERAL (
    SELECT d.close_price, LEAD(d.close_price) OVER (ORDER BY d.trade_date DESC) AS prev_close
    FROM (
        SELECT trade_date, close_price FROM daily_price
        WHERE security_id = h.security_id ORDER BY trade_date DESC LIMIT 2
    ) d
    ORDER BY d.trade_date DESC LIMIT 1
) p ON true
WHERE h.user_id = %s AND h.quantity > 0
ORDER BY h.security_id;
```

對每檔持股查出最近兩筆行情，以最新收盤估市值，以前一筆收盤計算今日損益。未實現損益是估計賣出淨額減成本，報酬率以成本為分母。沒有行情時仍顯示持股，市值不計入總資產。讀取現金與持股時持有帳戶共享鎖，防止一筆成交插入兩次讀取之間，讓畫面讀到不同交易狀態的現金與股數。

## 凍結帳戶

```sql
SELECT user_id FROM account WHERE user_id = %s FOR UPDATE;
UPDATE account SET status = %s WHERE user_id = %s
RETURNING user_id, available_cash, frozen_cash, status;
```

Admin 在同一個交易內鎖定並更新帳戶。下單若先持有帳戶鎖，可完成該筆委託。凍結若先取得鎖，後續下單讀到新狀態就拒絕。已存在的待成交委託可取消，若到結算時帳戶仍凍結則失效。

## 全站交易統計

```sql
SELECT o.security_id, s.security_name, COUNT(*) AS order_count,
       COUNT(*) FILTER (WHERE o.status = %(filled)s) AS filled_count,
       ROUND(COUNT(*) FILTER (WHERE o.status = %(filled)s)::numeric
             / NULLIF(COUNT(*) FILTER (WHERE o.status IN (%(filled)s, %(expired)s)), 0), 4)
         AS fill_rate,
       COALESCE(SUM(o.quantity) FILTER (WHERE o.status = %(filled)s), 0) AS filled_shares
FROM orders o JOIN security s USING (security_id)
WHERE o.belong_date BETWEEN %(start)s AND %(end)s
GROUP BY o.security_id, s.security_name
ORDER BY order_count DESC, o.security_id LIMIT %(limit)s;
```

以歸屬日為篩選範圍，按證券統計所有委託、已成交筆數與股數。委託成交率以已成交和已失效筆數為分母，排除待成交與取消，沒有已結算委託時回傳 NULL。

## 交易邊界與併行證據

全系統交易路徑依序取得 `TRADING_CALENDAR (FOR SHARE) → ORDERS → ACCOUNT → HOLDING` 的鎖，可以略過無關資料列。下單只新增委託，持有帳戶鎖時無須等待既有委託。取消與結算先鎖同一委託列，後取得鎖者會看到先提交的狀態並停止處理。取消賣單直接鎖持股，之後無須鎖帳戶。管理員設為休市時先取得原日期的日曆列排他鎖，若有待成交委託，再按日期順序鎖定下一個交易日，並在同一筆交易中順延委託及更新日曆。下單持有原日期共享鎖時，變更必須等待，所以先完成的委託也會一併順延。這些路徑不需反向等待前序的列鎖。

凍結金額由相同的 `buy_freeze_amount(price, quantity)` 在下單、成交及退回時重算，委託表無須另存一份。每個帳戶的凍結現金必須等於其待成交買單的凍結金額總和，每檔持股的凍結股數必須等於其待成交賣單的股數總和。

`tests/test_concurrency.py` 以 Barrier 同時啟動各自持有資料庫連線的執行緒，使用已提交的種子資料，並驗證下列情境。

- 兩筆各賣 600 股，持股僅有 1,000 股，只有一筆能凍結股數。
- 十筆同時買入，現金僅夠三筆，只有三筆成功，現金不會透支。
- 重複 30 次同時取消與結算，每筆只能由一方完成，現金不得重複釋放，成交列只在成交時存在。
- 同時凍結與下單，由帳戶鎖決定先後。凍結提交後的新委託一定被拒絕。
- 休市設定與下單競爭，已接受的委託會順延，休市日不得留下待成交委託。

## 索引與已知限制

- `idx_orders_pending_belong` 用待成交部分索引篩歸屬日，供結算及休市順延使用。
- `idx_orders_user_submit` 支援依使用者查詢、依送出時間倒序分頁，另以委託 ID 解決同時間排序。
- `daily_price` 的主鍵 `(security_id, trade_date)` 支援 LATERAL 依證券反向取最近兩筆行情。
- 成交明細以證券目前的類別稅率重算。若 Admin 事後改類別，歷史成交頁顯示的稅額與淨額可能變動，已入帳現金與已儲存的實現損益維持原值。專案報告假設稅率固定。
