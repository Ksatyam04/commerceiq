WITH facts AS (
    SELECT customer_id, product_id, country, event_local, unit_price, bucket
    FROM read_parquet($1)
), identified_purchases AS (
    SELECT *, date_trunc('month', event_local)::DATE AS activity_month,
        min(date_trunc('month', event_local)::DATE) OVER (PARTITION BY customer_id) AS cohort_month
    FROM facts
    WHERE bucket = 'sale' AND unit_price > 0 AND customer_id IS NOT NULL
), members AS (
    SELECT DISTINCT cohort_month, customer_id FROM identified_purchases
    WHERE ($6::DATE IS NULL OR cohort_month >= date_trunc('month', $6::DATE))
      AND ($7::DATE IS NULL OR cohort_month <= date_trunc('month', $7::DATE))
), sizes AS (
    SELECT cohort_month, count(*) AS cohort_size
    FROM members GROUP BY cohort_month ORDER BY cohort_month DESC LIMIT 37
), grid AS (
    SELECT cohort_month, cohort_size, n AS month_index,
        (cohort_month + n * INTERVAL '1 month')::DATE AS activity_month
    FROM sizes CROSS JOIN range($8::INTEGER) AS offsets(n)
    WHERE year(cohort_month + n * INTERVAL '1 month') <= 9999
), active AS (
    SELECT p.cohort_month, p.activity_month, count(DISTINCT p.customer_id) AS active_customers
    FROM (SELECT * FROM identified_purchases WHERE {filters}) p
    JOIN grid g USING (cohort_month, activity_month)
    GROUP BY p.cohort_month, p.activity_month
), calendar AS (
    SELECT DISTINCT activity_month,
        greatest(activity_month, coalesce($2::DATE, activity_month)) AS start_day,
        least((activity_month + INTERVAL '1 month' - INTERVAL '1 day')::DATE,
            coalesce($3::DATE, DATE '9999-12-31')) AS end_day
    FROM grid
), calendar_days AS (
    SELECT c.activity_month, (c.activity_month + n::INTEGER) AS day
    FROM calendar c CROSS JOIN range(31) AS offsets(n)
    WHERE (c.activity_month + n::INTEGER) BETWEEN c.start_day AND c.end_day
), actual_days AS (
    SELECT DISTINCT event_local::DATE AS day FROM facts
    WHERE event_local IS NOT NULL
), observation AS (
    SELECT c.activity_month, count(*) AS window_days,
        count(*) FILTER (WHERE NOT list_contains($12::DATE[], c.day)
            AND c.day BETWEEN $9::DATE AND $10::DATE
            AND (a.day IS NOT NULL OR $11::BOOLEAN))
            AS observed_days
    FROM calendar_days c LEFT JOIN actual_days a USING (day)
    GROUP BY c.activity_month
)
SELECT g.cohort_month, g.month_index, g.cohort_size, coalesce(a.active_customers, 0) AS active_customers,
    coalesce(o.observed_days, 0) AS observed_days, coalesce(o.window_days, 0) AS window_days
FROM grid g
LEFT JOIN active a USING (cohort_month, activity_month)
LEFT JOIN observation o USING (activity_month)
ORDER BY g.cohort_month DESC, g.month_index
