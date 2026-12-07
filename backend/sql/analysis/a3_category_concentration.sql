-- 使用者：系統管理員、資料分析師。
-- 目的：找出全站目前持股市值最集中的證券類別。
-- 輸出：證券類別、已估值市值、缺報價證券檔數、市值占比。
WITH positions AS (
    SELECT security_id, SUM(quantity) AS shares
    FROM holding
    WHERE quantity > 0
    GROUP BY security_id
), category_values AS (
    SELECT c.category_name,
           SUM(h.shares * p.close_price) AS market_value,
           COUNT(*) FILTER (WHERE p.close_price IS NULL) AS unpriced_securities
    FROM positions h
    JOIN security s USING (security_id)
    JOIN security_category c USING (category_id)
    LEFT JOIN LATERAL (
        SELECT close_price
        FROM daily_price
        WHERE security_id = h.security_id
          AND trade_date <= (CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Taipei')::date
        ORDER BY trade_date DESC
        LIMIT 1
    ) p ON TRUE
    GROUP BY c.category_name
)
SELECT category_name, market_value, unpriced_securities,
       ROUND(market_value / NULLIF(SUM(market_value) OVER (), 0), 4) AS value_share
FROM category_values
ORDER BY market_value DESC NULLS LAST, category_name;
