-- Dataset "sales_by_category": one row per purchase day and product
-- category, read from the star (gold.fct_order_items and gold.dim_product).
-- Used only by the "Revenue by product category" chart.
--
-- Why the fact and not obt_orders: an order can hold items of several
-- categories, so a category cut has to be made at ITEM grain. The value
-- summed is item_total_value (price plus freight of the item), which adds up
-- to obt_orders.total_order_value per order, so this chart's total equals
-- the Revenue tile.
--
-- The join is on product_key, the key of one VERSION of a product: each
-- item is counted under the category its product had on the day of the
-- sale (dim_product is a type 2 dimension). product_key is unique in the
-- dimension, so the join cannot multiply fact rows.
--
-- Same status rule as the sales tiles: canceled and unavailable orders are
-- left out. Every fact row has an item by definition.
--
-- A chart of 70-odd categories is unreadable, so the ten largest by revenue
-- over ALL landed data keep their name and the rest are grouped. The ranking
-- ignores the dashboard's date filter on purpose: the bars stay the same
-- ten when the dates change, only their lengths move.

with items as (

    select
        f.purchase_date,
        p.product_category,
        f.item_total_value
    from gold.fct_order_items as f
    inner join gold.dim_product as p
        on f.product_key = p.product_key
    where f.order_status not in ('canceled', 'unavailable')

),

ranked as (

    select
        product_category,
        row_number() over (order by sum(item_total_value) desc, product_category) as category_rank
    from items
    group by product_category

)

select
    items.purchase_date,
    case
        when ranked.category_rank <= 10 then items.product_category
        else 'all other categories'
    end as product_category,
    count(*) as items_sold,
    sum(items.item_total_value) as sales_value
from items
inner join ranked
    on items.product_category = ranked.product_category
group by all
