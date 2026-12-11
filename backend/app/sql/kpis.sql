WITH facts AS (
    SELECT *, {group_key} AS g
    FROM read_parquet($1)
    WHERE {filters}
), chosen AS (
    SELECT g
    FROM facts
    {group_selection}
), scoped AS (
    SELECT f.* FROM facts f JOIN chosen c ON f.g IS NOT DISTINCT FROM c.g
), amounts AS (
    SELECT {amount_key} AS g,
        count(*) AS source_rows,
        count(*) FILTER (WHERE bucket = 'sale') AS sale_rows,
        count(*) FILTER (WHERE bucket = 'return') AS return_rows,
        count(*) FILTER (WHERE bucket = 'excluded') AS excluded_rows,
        count(*) FILTER (WHERE bucket = 'unparseable') AS unparseable_rows,
        coalesce(sum(signed_amount), 0) AS raw_amount,
        coalesce(sum(signed_amount) FILTER (WHERE bucket = 'sale'), 0) AS sales,
        coalesce(sum(signed_amount) FILTER (WHERE bucket = 'return'), 0) AS returns,
        coalesce(sum(signed_amount) FILTER (WHERE bucket = 'excluded'), 0) AS excluded_amount,
        coalesce(sum(quantity) FILTER (WHERE bucket = 'sale'), 0) AS sold_units,
        coalesce(sum(signed_amount) FILTER (WHERE bucket = 'sale' AND unit_price > 0), 0) AS paid_sales,
        count(DISTINCT invoice_id) FILTER (WHERE bucket = 'sale' AND unit_price > 0) AS paid_orders,
        count(*) FILTER (WHERE bucket = 'sale' AND unit_price > 0) AS paid_lines,
        count(*) FILTER (WHERE bucket = 'sale' AND unit_price > 0 AND customer_id IS NULL) AS anonymous_paid_lines
    FROM scoped {amount_group}
), purchaser_orders AS (
    SELECT g, customer_id, count(DISTINCT invoice_id) AS orders
    FROM scoped WHERE bucket = 'sale' AND unit_price > 0 AND customer_id IS NOT NULL
    GROUP BY g, customer_id
), purchasers AS (
    SELECT g, count(*) AS identified, count(*) FILTER (WHERE orders >= 2) AS repeat
    FROM purchaser_orders GROUP BY g
), dimension_sales AS (
    SELECT g, grouping(product_id) AS is_country,
        CASE WHEN grouping(product_id) = 1 THEN country ELSE product_id END AS dimension_value,
        sum(signed_amount) AS amount
    FROM scoped WHERE bucket = 'sale'
    GROUP BY GROUPING SETS ((g, product_id), (g, country))
), concentration AS (
    SELECT g,
        max(amount) FILTER (WHERE is_country = 0) AS top_product,
        max(amount) FILTER (WHERE is_country = 1 AND dimension_value IS NOT NULL) AS top_country
    FROM dimension_sales GROUP BY g
)
SELECT a.*, coalesce(p.identified, 0) AS identified, coalesce(p.repeat, 0) AS repeat,
    c.top_product, c.top_country,
    a.raw_amount - (a.sales + a.returns + a.excluded_amount) AS reconciliation_difference
FROM amounts a
LEFT JOIN purchasers p ON a.g IS NOT DISTINCT FROM p.g
LEFT JOIN concentration c ON a.g IS NOT DISTINCT FROM c.g
ORDER BY {result_order}
