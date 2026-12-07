-- 使用者：系統管理員、資料分析師。
-- 目的：找出平均每日市場成交量比前一週成長最多的證券。
-- 輸出：證券代號、前一週與最近一週的日均成交量、成長百分比。
WITH params AS (
    SELECT MAX(trade_date) + 1 AS end_date FROM daily_price
), weekly_volume AS (
    SELECT d.security_id,
           AVG(d.volume) FILTER (WHERE d.trade_date < p.end_date - 7) AS prev_avg,
           AVG(d.volume) FILTER (WHERE d.trade_date >= p.end_date - 7) AS recent_avg
    FROM daily_price d
    CROSS JOIN params p
    WHERE d.trade_date >= p.end_date - 14 AND d.trade_date < p.end_date
    GROUP BY d.security_id
)
SELECT security_id,
       ROUND(prev_avg, 2) AS prev_avg_volume,
       ROUND(recent_avg, 2) AS recent_avg_volume,
       ROUND(100 * (recent_avg - prev_avg) / prev_avg, 2) AS growth_pct
FROM weekly_volume
WHERE recent_avg > prev_avg
ORDER BY growth_pct DESC, security_id
LIMIT 10;
