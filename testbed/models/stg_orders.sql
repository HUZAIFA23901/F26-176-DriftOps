{{ config(materialized='view') }}

SELECT
    order_id,
    customer_id,
    product_id,
    order_date,
    status,
    quantity,
    amount_cents,
    order_total
FROM raw.raw_orders
