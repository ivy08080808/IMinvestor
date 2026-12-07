-- 使用者：系統管理員、資料分析師。
-- 目的：將 MongoDB 搜尋、瀏覽事件歸屬到證券並加總。
-- 輸出：證券、搜尋次數、個股瀏覽次數、關心次數。
-- 由 scripts.security_interest 傳入 MongoDB 彙總結果與排名上限。
WITH events AS (
    SELECT event_type,
           LOWER(BTRIM(keyword)) AS keyword,
           SUM(event_count) AS event_count
    FROM jsonb_to_recordset(%s)
        AS e(event_type text, keyword text, event_count bigint)
    WHERE BTRIM(keyword) <> ''
    GROUP BY event_type, LOWER(BTRIM(keyword))
), search_candidates AS (
    SELECT e.keyword, e.event_count, s.security_id, CASE
        WHEN LOWER(s.security_id) = e.keyword THEN 1
        WHEN LOWER(s.security_name) = e.keyword THEN 2
        ELSE 3
    END AS priority
    FROM events e
    JOIN security s
      ON STARTS_WITH(LOWER(s.security_id), e.keyword)
      OR STRPOS(LOWER(s.security_name), e.keyword) > 0
    WHERE e.event_type = 'search'
), ranked_matches AS (
    SELECT *,
           RANK() OVER (PARTITION BY keyword ORDER BY priority) AS match_rank,
           COUNT(*) OVER (PARTITION BY keyword, priority) AS matches_at_priority
    FROM search_candidates
), attributed_events AS (
    SELECT security_id, 'search' AS event_type, event_count
    FROM ranked_matches
    WHERE match_rank = 1 AND matches_at_priority = 1

    UNION ALL

    SELECT s.security_id, e.event_type, e.event_count
    FROM events e
    JOIN security s ON LOWER(s.security_id) = e.keyword
    WHERE e.event_type = 'view_security'
)
SELECT s.security_id, s.security_name,
       COALESCE(SUM(e.event_count) FILTER (WHERE e.event_type = 'search'), 0) AS search_count,
       COALESCE(SUM(e.event_count) FILTER (WHERE e.event_type = 'view_security'), 0) AS view_count,
       SUM(e.event_count) AS interest_count
FROM attributed_events e
JOIN security s USING (security_id)
GROUP BY s.security_id, s.security_name
ORDER BY interest_count DESC, s.security_id
LIMIT %s;
