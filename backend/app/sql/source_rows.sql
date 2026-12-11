SELECT upload_id, sheet_name, source_row_number, invoice_id, product_id, event_local,
    quantity, unit_price, signed_amount, customer_id, country, bucket, rule_codes
FROM read_parquet($1)
WHERE {filters}
  AND ($6::VARCHAR IS NULL OR bucket = $6 OR ($6 = 'accepted' AND bucket IN ('sale', 'return')))
  AND ($7::VARCHAR IS NULL OR list_contains(rule_codes, $7))
  AND (NOT $12::BOOLEAN OR (bucket = 'sale' AND unit_price > 0))
  AND ($8::UUID IS NULL OR (upload_id, sheet_name, source_row_number) > ($8::UUID, $9::VARCHAR, $10::BIGINT))
ORDER BY upload_id, sheet_name, source_row_number
LIMIT $11
