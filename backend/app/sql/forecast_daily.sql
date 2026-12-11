-- Daily observed sold units, independently of the calendar's dataset-wide source coverage.
SELECT product_id, CAST(event_local AS DATE) AS day, sum(quantity) AS sold_units
FROM read_parquet($1)
WHERE bucket = 'sale'
  AND event_local >= $2::DATE AND CAST(event_local AS DATE) <= $3::DATE
  AND product_id IN (SELECT unnest($4::VARCHAR[]))
  AND ($5::VARCHAR IS NULL OR country = $5)
GROUP BY product_id, day
ORDER BY product_id, day
