-- 使用者：系統管理員、資料分析師。
-- 目的：從委託量最高的證券中找出成交率偏低的標的。
-- 輸出：證券、委託總數、成交筆數、成交率、成交股數。
WITH params AS (
    SELECT (CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Taipei')::date + 1 AS end_date
)
SELECT o.security_id,
       s.security_name,
       COUNT(*) AS order_count,
       COUNT(*) FILTER (WHERE o.status = '已成交') AS filled_count,
       ROUND(
           COUNT(*) FILTER (WHERE o.status = '已成交')::numeric
           / NULLIF(COUNT(*) FILTER (WHERE o.status IN ('已成交', '已失效')), 0),
           4
       ) AS fill_rate,
       COALESCE(SUM(o.quantity) FILTER (WHERE o.status = '已成交'), 0) AS filled_shares
FROM orders o
JOIN security s USING (security_id)
CROSS JOIN params p
WHERE o.belong_date >= p.end_date - 30 AND o.belong_date < p.end_date
GROUP BY o.security_id, s.security_name
ORDER BY order_count DESC, fill_rate ASC NULLS LAST, o.security_id
LIMIT 50;
