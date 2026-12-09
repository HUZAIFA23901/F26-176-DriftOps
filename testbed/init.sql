-- ==============================================================================
-- DriftOps Warehouse Initialization Script
-- Project ID: F26-176-DriftOps
-- Target: testbed/init.sql
--
-- Baseline ("expected contract") state of the raw warehouse. The shadow sandbox
-- seeds this script, then applies the drift under test on top of it
-- (src/orchestrator/runner.py: _simulate_upstream_drift).
--
-- Tables:
--   raw.raw_customers  (10 rows)  -> analytics.stg_customers -> analytics.customers
--   raw.raw_orders     (12 rows)  -> analytics.stg_orders
--   raw.raw_products   (8 rows)   -> analytics.stg_products
--   raw.raw_payments   (12 rows)  -> analytics.stg_payments
-- ==============================================================================

-- Create target schemas
CREATE SCHEMA IF NOT EXISTS raw;
CREATE SCHEMA IF NOT EXISTS analytics;

-- Drop tables (children first) for idempotent execution
DROP TABLE IF EXISTS raw.raw_payments CASCADE;
DROP TABLE IF EXISTS raw.raw_orders CASCADE;
DROP TABLE IF EXISTS raw.raw_products CASCADE;
DROP TABLE IF EXISTS raw.raw_customers CASCADE;

-- ------------------------------------------------------------------------------
-- 1. Customers
-- ------------------------------------------------------------------------------
CREATE TABLE raw.raw_customers (
    id INT PRIMARY KEY,
    customer_phone VARCHAR(50),
    email VARCHAR(100) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    status VARCHAR(20) NOT NULL DEFAULT 'ACTIVE',
    loyalty_tier VARCHAR(20),
    country_code CHAR(2),
    legacy_fax_number VARCHAR(30)
);

INSERT INTO raw.raw_customers (id, customer_phone, email, created_at, status, loyalty_tier, country_code, legacy_fax_number) VALUES
    (1, '+1-555-0101', 'elena.rostova@example.com', '2024-01-15 08:30:00', 'ACTIVE', '3', 'US', NULL),
    (2, '+1-555-0102', 'marcus.vance@example.com', '2024-01-16 09:45:12', 'ACTIVE', '1', 'US', '+1-555-9102'),
    (3, '+1-555-0103', 'sarah.connor@example.com', '2024-01-17 11:20:05', 'VERIFIED', '2', 'CA', NULL),
    (4, '+1-555-0104', 'kenji.sato@example.com', '2024-01-18 14:15:30', 'ACTIVE', '2', 'JP', NULL),
    (5, '+1-555-0105', 'amara.okafor@example.com', '2024-01-19 16:50:22', 'ACTIVE', '1', 'NG', NULL),
    (6, '+1-555-0106', 'lucas.silva@example.com', '2024-01-20 10:05:40', 'INACTIVE', '1', 'BR', '+1-555-9106'),
    (7, '+1-555-0107', 'chloe.dupont@example.com', '2024-01-21 13:40:15', 'ACTIVE', '3', 'FR', NULL),
    (8, '+1-555-0108', 'liam.gallagher@example.com', '2024-01-22 15:25:50', 'VERIFIED', '2', 'IE', NULL),
    (9, '+1-555-0109', 'priya.sharma@example.com', '2024-01-23 17:10:08', 'ACTIVE', '3', 'IN', NULL),
    (10, '+1-555-0110', 'david.kim@example.com', '2024-01-24 19:35:45', 'ACTIVE', '1', 'KR', NULL);

-- ------------------------------------------------------------------------------
-- 2. Products
-- ------------------------------------------------------------------------------
CREATE TABLE raw.raw_products (
    product_id INT PRIMARY KEY,
    product_name VARCHAR(100) NOT NULL,
    category VARCHAR(50) NOT NULL,
    unit_price NUMERIC(10, 2) NOT NULL,
    sku VARCHAR(30) NOT NULL,
    stock_qty INTEGER NOT NULL DEFAULT 0,
    is_active BOOLEAN NOT NULL DEFAULT TRUE
);

INSERT INTO raw.raw_products (product_id, product_name, category, unit_price, sku, stock_qty, is_active) VALUES
    (101, 'Espresso Beans 1kg', 'coffee', 18.50, 'COF-ESP-1000', 140, TRUE),
    (102, 'Filter Roast 500g', 'coffee', 11.25, 'COF-FIL-0500', 95, TRUE),
    (103, 'Ceramic Mug', 'merch', 9.00, 'MER-MUG-0001', 60, TRUE),
    (104, 'Pour-Over Kit', 'equipment', 34.99, 'EQP-POK-0001', 25, TRUE),
    (105, 'Oat Milk 1L', 'dairy-free', 2.80, 'DRF-OAT-1000', 300, TRUE),
    (106, 'Paper Filters x100', 'equipment', 4.50, 'EQP-FLT-0100', 210, TRUE),
    (107, 'Cold Brew Bottle', 'equipment', 22.00, 'EQP-CBB-0001', 0, FALSE),
    (108, 'Gift Card 25', 'gift', 25.00, 'GFT-CRD-0025', 999, TRUE);

-- ------------------------------------------------------------------------------
-- 3. Orders
-- ------------------------------------------------------------------------------
CREATE TABLE raw.raw_orders (
    order_id INT PRIMARY KEY,
    customer_id INT NOT NULL REFERENCES raw.raw_customers (id),
    product_id INT NOT NULL REFERENCES raw.raw_products (product_id),
    order_date DATE NOT NULL,
    status VARCHAR(20) NOT NULL,
    quantity INTEGER NOT NULL,
    amount_cents BIGINT NOT NULL,
    order_total NUMERIC(10, 2) NOT NULL,
    legacy_notes VARCHAR(200)
);

INSERT INTO raw.raw_orders (order_id, customer_id, product_id, order_date, status, quantity, amount_cents, order_total, legacy_notes) VALUES
    (1001, 1, 101, '2024-02-01', 'COMPLETED', 2, 3700, 37.00, NULL),
    (1002, 2, 103, '2024-02-02', 'COMPLETED', 1, 900, 9.00, 'gift wrap'),
    (1003, 3, 104, '2024-02-03', 'SHIPPED', 1, 3499, 34.99, NULL),
    (1004, 1, 105, '2024-02-04', 'COMPLETED', 6, 1680, 16.80, NULL),
    (1005, 4, 102, '2024-02-05', 'PLACED', 2, 2250, 22.50, NULL),
    (1006, 5, 106, '2024-02-06', 'RETURNED', 1, 450, 4.50, 'damaged box'),
    (1007, 7, 108, '2024-02-07', 'COMPLETED', 1, 2500, 25.00, NULL),
    (1008, 8, 101, '2024-02-08', 'SHIPPED', 1, 1850, 18.50, NULL),
    (1009, 9, 104, '2024-02-09', 'COMPLETED', 1, 3499, 34.99, NULL),
    (1010, 10, 103, '2024-02-10', 'PLACED', 3, 2700, 27.00, NULL),
    (1011, 3, 105, '2024-02-11', 'COMPLETED', 4, 1120, 11.20, NULL),
    (1012, 6, 102, '2024-02-12', 'CANCELLED', 1, 1125, 11.25, 'customer request');

-- ------------------------------------------------------------------------------
-- 4. Payments
-- ------------------------------------------------------------------------------
CREATE TABLE raw.raw_payments (
    payment_id INT PRIMARY KEY,
    order_id INT NOT NULL REFERENCES raw.raw_orders (order_id),
    payment_method VARCHAR(20) NOT NULL,
    amount NUMERIC(10, 2) NOT NULL,
    currency CHAR(3) NOT NULL DEFAULT 'USD',
    paid_at TIMESTAMPTZ NOT NULL
);

INSERT INTO raw.raw_payments (payment_id, order_id, payment_method, amount, currency, paid_at) VALUES
    (5001, 1001, 'card', 37.00, 'USD', '2024-02-01 10:12:00+00'),
    (5002, 1002, 'card', 9.00, 'USD', '2024-02-02 11:03:00+00'),
    (5003, 1003, 'paypal', 34.99, 'CAD', '2024-02-03 09:47:00+00'),
    (5004, 1004, 'card', 16.80, 'USD', '2024-02-04 14:20:00+00'),
    (5005, 1005, 'bank_transfer', 22.50, 'JPY', '2024-02-05 08:05:00+00'),
    (5006, 1006, 'card', 4.50, 'USD', '2024-02-06 16:31:00+00'),
    (5007, 1007, 'gift_card', 25.00, 'EUR', '2024-02-07 12:00:00+00'),
    (5008, 1008, 'card', 18.50, 'EUR', '2024-02-08 13:44:00+00'),
    (5009, 1009, 'paypal', 34.99, 'USD', '2024-02-09 18:09:00+00'),
    (5010, 1010, 'card', 27.00, 'USD', '2024-02-10 19:55:00+00'),
    (5011, 1011, 'card', 11.20, 'CAD', '2024-02-11 07:30:00+00'),
    (5012, 1012, 'bank_transfer', 11.25, 'USD', '2024-02-12 15:15:00+00');
