-- Dataset "sales_orders": one row per order that counts as a sale.
-- Read from gold.obt_orders, the one-row-per-order table, so summing a value
-- here can never count an order twice.
--
-- WHICH ORDERS COUNT AS SALES (the where clause below):
--   * not canceled and not unavailable: those orders were never fulfilled;
--   * at least one item: an order with no item rows has no basket value
--     (total_order_value is null), so it can add nothing to revenue, and
--     leaving it out keeps  average order value = revenue / orders  exact.
-- Orders still on their way (shipped, invoiced, processing, approved) ARE
-- sales: the customer bought, the parcel has not arrived yet.
--
-- The widgets compute:
--   revenue               SUM(sales_value)
--   orders                SUM(sale_order)     (the column is always 1)
--   average order value   AVG(sales_value)
--
-- The dashboard's date filter acts on purchase_date, the day of the order.

select
    order_id,
    purchase_date,
    customer_state,
    order_status,
    1 as sale_order,
    -- item prices plus freight: the project's definition of "sales"
    total_order_value as sales_value
from gold.obt_orders
where
    order_status not in ('canceled', 'unavailable')
    and has_items
