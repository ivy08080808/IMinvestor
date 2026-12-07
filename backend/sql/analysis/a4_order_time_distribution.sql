-- 使用者：系統管理員、資料分析師。
-- 目的：依委託實際送出時間找出下單尖峰。
-- 輸出：休市日或交易時段、委託量、下單人數、委託占比。
WITH params AS (
    SELECT (CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Taipei')::date + 1 AS end_date
), classified AS (
    SELECT o.user_id, CASE
        WHEN NOT COALESCE(c.is_trading_day, EXTRACT(ISODOW FROM o.submit_time) < 6)
            THEN '休市日'
        WHEN o.submit_time::time < TIME '09:00' THEN '盤前'
        WHEN o.submit_time::time < TIME '13:30' THEN '盤中'
        WHEN o.submit_time::time < TIME '15:00' THEN '收盤至結算'
        ELSE '15:00 後'
    END AS phase
    FROM orders o
    LEFT JOIN trading_calendar c ON c.calendar_date = o.submit_time::date
    CROSS JOIN params p
    WHERE o.submit_time >= p.end_date - 30 AND o.submit_time < p.end_date
)
SELECT phase,
       COUNT(*) AS order_count,
       COUNT(DISTINCT user_id) AS ordering_users,
       ROUND(COUNT(*) / SUM(COUNT(*)) OVER (), 4) AS order_share
FROM classified
GROUP BY phase
ORDER BY order_count DESC, phase;
