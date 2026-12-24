-- MySQL 8 / V8 开发库。已有业务时钟和业务单据一律保留。
-- 使用无待提交事务的独立连接，先核对 SELECT DATABASE(), @@server_uuid。
-- 默认只核查。仅在确认目标是开发库后，在同一连接设置一次性标记再执行本文件。
-- SET @demo_clock_for = 'development:数据库名:服务器UUID';
-- 仅补齐 PRJ-001 开发样本缺失的时钟，已有时钟停用或推进时不回拨。
-- 旧报价按冻结的业务时间在演示接口只读回放，原始单据继续用于审计。
SET @clock_confirmed = COALESCE(
    BINARY @demo_clock_for = BINARY CONCAT('development:', DATABASE(), ':', @@server_uuid), 0
);
SET @demo_clock_for = NULL;
SET @clock_lock = NULL;
START TRANSACTION;
SELECT name INTO @clock_lock FROM platform_locks
WHERE name = 'business' AND @clock_confirmed = 1 FOR UPDATE;

INSERT INTO v8_clock (project_id, business_at)
SELECT b.project_id, MIN(b.adopted_at)
FROM v8_portal p
JOIN v8_employees e ON e.employee_id = p.employee_id AND e.enabled = 1
JOIN v8_bases b ON b.project_id = e.project_id AND b.enabled = 1
LEFT JOIN v8_clock c ON c.project_id = b.project_id
WHERE @clock_confirmed = 1 AND @clock_lock = 'business'
  AND p.slot = 1 AND e.employee_id = 'EMP-001' AND b.project_id = 'PRJ-001'
  AND c.project_id IS NULL
GROUP BY b.project_id
HAVING COUNT(*) = 3 AND SUM(CASE
    WHEN b.basis_id IN ('BASIS-2200', 'BASIS-2250', 'BASIS-2300')
     AND b.adopted_at = '2026-10-16T18:00:00+08:00'
     AND b.expires_at = '2026-10-19T00:00:00+08:00'
     AND b.product->>'$.ticker' = 'C2701'
     AND b.product->>'$.as_of' = '2026-10-16'
     AND b.product->>'$.sales_cutoff' = b.expires_at
     AND b.product->'$.fixing_dates' = JSON_ARRAY(
         '2026-10-19','2026-10-20','2026-10-21','2026-10-22','2026-10-23'
     )
    THEN 1 ELSE 0 END) = COUNT(*);
SELECT ROW_COUNT() AS clocks_added;
COMMIT;

-- 按北京时间核查这一期样本。旧版报价时间使用 UTC，转换时无需 MySQL 时区表。
SELECT e.project_id, c.business_at, COUNT(q.quote_id) AS quotes,
       SUM(CASE WHEN q.payload->>'$.expires_at' LIKE '%+00:00'
                 AND LEFT(q.payload->>'$.expires_at', 19) > '2026-10-18T16:00:00'
                THEN 1 ELSE 0 END) AS legacy_after_cutoff
FROM v8_employees e
LEFT JOIN v8_clock c ON c.project_id = e.project_id
LEFT JOIN v3_quotes q ON q.project_id = e.project_id
  AND q.payload->>'$.status' = 'quoted'
  AND q.payload->>'$.basis.product.ticker' = 'C2701'
  AND q.payload->>'$.basis.product.sales_cutoff' = '2026-10-19T00:00:00+08:00'
WHERE e.employee_id = 'EMP-001' AND e.project_id = 'PRJ-001'
GROUP BY e.project_id, c.business_at;
