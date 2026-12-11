($2::DATE IS NULL OR event_local >= $2::DATE)
AND ($3::DATE IS NULL OR event_local::DATE <= $3::DATE)
AND ($4::VARCHAR IS NULL OR product_id = $4)
AND ($5::VARCHAR IS NULL OR country = $5)
