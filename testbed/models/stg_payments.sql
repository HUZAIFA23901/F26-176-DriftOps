{{ config(materialized='view') }}

SELECT
    payment_id,
    order_id,
    payment_method,
    amount,
    paid_at
FROM raw.raw_payments
