{{ config(materialized='view') }}

SELECT
    product_id,
    product_name,
    category,
    unit_price,
    sku,
    stock_qty
FROM raw.raw_products
