# Gold: the star schema and the wide orders table

Gold is the third layer of the medallion design, and the one people query. Silver made
the data trustworthy; gold arranges it for analysis. It holds two things, both in the
`gold` schema (`dev_gold` on the `dev` target):

- a **star schema**: one fact table of sold items, surrounded by four dimensions;
- **`obt_orders`**, one wide table with one row per order, for dashboards.

The models are in [models/marts/](../models/marts/), their descriptions, contracts and
tests in [models/marts/_marts__models.yml](../models/marts/_marts__models.yml).

## Run it

```powershell
. .\scripts\load-env.ps1
```

```powershell
dbt build --select marts
```

That builds the six tables and runs their 92 tests, in about a minute on the 2X-Small
warehouse. It reads the silver views, so silver must exist (`dbt build` with no selector
builds everything in order).

## The concepts, briefly

**Fact and dimension.** A *fact table* records events that can be measured: an item
was sold, for this price. A *dimension table* describes the things the event involves:
the customer, the product, the seller, the day. Facts are long and narrow (keys and
numbers); dimensions are short and wide (descriptive text). A query joins the fact to
the dimensions it needs, filters and groups by dimension columns, and sums fact
columns. Drawn with the fact in the middle, the shape is a star.

**Grain.** What one row of a table stands for. It is the first thing to decide and the
first thing to state, because every number in the table means "per one of those". Most
wrong totals come from joining two tables of different grain without noticing.

**Measure.** A number in a fact table. *Additive* measures (price, freight) can be
summed along any dimension. Others cannot: a review score can be averaged but not
summed, and an order's payment repeated on each of its items must not be summed at all.

**Natural and surrogate keys.** A *natural key* comes from the source system
(`seller_id`). A *surrogate key* is made up by the warehouse (`seller_key`) and exists
only to join the fact to the dimension. The reason to have one is in
[Key design](#key-design).

## The star

```mermaid
erDiagram
    dim_customer ||--o{ fct_order_items : "customer_key"
    dim_product  ||--o{ fct_order_items : "product_key"
    dim_seller   ||--o{ fct_order_items : "seller_key"
    dim_date     ||--o{ fct_order_items : "purchase_date"
    dim_date     ||--o{ fct_order_items : "delivered_date"
    dim_date     ||--o{ fct_order_items : "estimated_delivery_date"
    obt_orders   ||--o{ fct_order_items : "order_id"
    dim_customer ||--o{ obt_orders : "customer_key"
    dim_date     ||--o{ obt_orders : "purchase_date"
    dim_date     ||--o{ obt_orders : "delivered_date"
    dim_date     ||--o{ obt_orders : "estimated_delivery_date"

    fct_order_items {
        string order_item_key PK
        string order_id "degenerate dimension"
        int order_item_number
        string customer_key FK
        string product_key FK
        string seller_key FK
        date purchase_date FK
        date delivered_date FK "nullable"
        date estimated_delivery_date FK
        string order_status
        decimal item_price "additive"
        decimal freight_value "additive"
        decimal item_total_value "additive"
        decimal allocated_payment_value "additive"
        timestamp _ingested_at "watermark"
    }
    dim_customer {
        string customer_key PK
        string customer_unique_id "natural key: the person"
        string customer_city
        string customer_state
        int order_count
        boolean is_repeat_customer
    }
    dim_product {
        string product_key PK
        string product_id "natural key"
        string product_category "English"
    }
    dim_seller {
        string seller_key PK
        string seller_id "natural key"
        string seller_city
        string seller_state
    }
    dim_date {
        date date_day PK
        int year_number
        string month_label
        date month_start_date
        date week_start_date
        string day_name
        boolean is_weekend
    }
    obt_orders {
        string order_id PK
        string customer_key FK
        date purchase_date FK
        date purchase_month
        boolean is_late
        int days_to_deliver
        decimal total_order_value
        decimal total_payment_value
        int review_score
    }
```

Only the main columns are drawn; the YAML file lists them all.

## The models and their grains

| Model | Grain (one row per) | Rows (landed data) | Built from |
|-------|---------------------|-------------------:|------------|
| `fct_order_items` | item of an order: (`order_id`, `order_item_number`) | 91,231 | `stg_olist__order_items`, plus order and payment values from the `int_` models and keys from the dimensions |
| `dim_customer` | person (`customer_unique_id`), plus an unknown row | 77,809 | `int_customers__unique_customers`, geolocation lookup |
| `dim_product` | product, plus an unknown row | 32,952 | `int_products__with_category` |
| `dim_seller` | seller, plus an unknown row | 3,096 | `stg_olist__sellers`, geolocation lookup |
| `dim_date` | calendar day, 2016-01-01 to 2020-12-31 | 1,827 | generated in SQL |
| `obt_orders` | order, every order | 80,450 | the `int_` models, `stg_olist__customers`, `dim_customer` |

"Landed data" means the months loaded so far (purchases through 2018-05, change batch
1). Each dimension except `dim_date` has one row more than its parent: the unknown
member.

## Key design

**Surrogate keys are md5 hashes**, built with `dbt_utils.generate_surrogate_key`:

| Key | Hash of |
|-----|---------|
| `fct_order_items.order_item_key` | `order_id`, `order_item_number` |
| `dim_customer.customer_key` | `customer_unique_id` |
| `dim_product.product_key` | `product_id` |
| `dim_seller.seller_key` | `seller_id` |

Why have them, when the natural ids are unique today:

- **History is coming.** These are *type 1* dimensions: one row per seller, showing the
  current address; a seller who moves is overwritten. Phase 5 makes sellers and products
  *type 2*: a change adds a row with its own validity dates. `seller_id` then repeats,
  so it can no longer identify a row; the key becomes a hash of `seller_id` and
  `valid_from`, one per version. The fact's `seller_key` column keeps its name, type and
  meaning, and queries written today keep working.
- **A hash is deterministic.** It is computed from the row, so it is the same on every
  run and in dev, CI and prod, and tables can be rebuilt in any order. A counter
  (1, 2, 3...) depends on insertion order and differs between environments.

**The fact reads its keys from the dimensions.** `fct_order_items` joins each dimension
on the natural id and takes the dimension's key; it does not compute the hash a second
time. Only the dimension decides what its key is, so Phase 5 changes one join condition
(add "and the purchase date falls within the version's validity") and nothing else.
The natural ids (`customer_unique_id`, `product_id`, `seller_id`) are also carried on
the fact for tracing.

**`dim_customer` and the per-order `customer_id`.** Orders only know `customer_id`,
which is new on every order. The fact translates it to the person through
`stg_olist__customers` (one row per `customer_id`, so the lookup cannot multiply rows)
and then finds `customer_key`. 79,780 landed orders with items map to 77,194 people.

**`dim_date` uses the date itself as its key.** A calendar day never gets versions, it
is already compact, and a date key can be filtered without a join
(`where purchase_date >= '2018-01-01'`).

**Role-playing dates.** The fact points at `dim_date` three times: `purchase_date`,
`delivered_date` and `estimated_delivery_date`. It is one table playing three roles; a
query joins it once per role under different aliases (see the last example query).

**Constraints.** The primary and foreign keys are declared in the YAML and recorded in
Unity Catalog, where Catalog Explorer draws them. On Databricks they are
*informational*: nothing stops a duplicate or an orphan. The `unique`, `not_null` and
`relationships` tests are what checks them. `not_null` constraints are enforced, with a
catch described under [Materialization and contracts](#materialization-and-contracts).

## Rules and why

### Order-level values in an item-level fact

Payments, reviews and delivery belong to the order. Joined naively to items, an order's
value is repeated on each of its items and a sum counts it several times. Each is
handled on purpose:

| Value | Where it is | Why |
|-------|-------------|-----|
| Payment | **Allocated** to items in the fact (`allocated_payment_value`); complete on `obt_orders` | Allocated, it is additive: "amount paid by category" is a plain sum |
| Review score | `obt_orders` only | A score cannot be split across items, and an average at item grain would count an order once per item |
| Delivery measures, flags | `obt_orders` only | Same reason |
| Delivery and estimate **dates** | The fact, as date keys | A date is filtered and grouped on, never summed |

To analyse reviews or delays by product or seller, join the fact to `obt_orders` on
`order_id` and choose deliberately what an order with three items means for the answer.

### The allocation rule

Payments are first summed to one row per order (silver). Then:

> An item receives the share of its order's payment that its own value
> (`item_price + freight_value`) is of the order's item value.

Cents are handled so that nothing is lost. Rounding each item's share separately would
turn 100.00 over three equal items into 33.33 three times, 99.99 in all. The model
rounds the *running total* instead and gives each item the difference from the item
before it:

| | Item 1 | Item 2 | Item 3 |
|---|---:|---:|---:|
| Cumulative share | 1/3 | 2/3 | 3/3 |
| Rounded cumulative amount | 33.33 | 66.67 | 100.00 |
| Allocated | 33.33 | 33.34 | 33.33 |

The pieces always add up to the order's payment exactly, and none can be negative.
Edge cases:

- **An order with items and no payment row** (one order, three items): the allocation
  is null, not 0. Nothing was recorded.
- **An order whose items are all worth 0** would be split evenly. None exists.
- **Orders with no items have no fact rows**, so their payments (129,727.85 BRL in the
  landed data) cannot be allocated. The fact's allocated total is therefore the payments
  of orders that have items; the complete payment total is on `obt_orders`.

A singular test,
[tests/fct_order_items__allocated_payment_adds_up_to_order.sql](../tests/fct_order_items__allocated_payment_adds_up_to_order.sql),
checks the rule order by order, to the cent. It earned its place: the first version of
the model computed "the previous item's cumulative share" with a second formula, the
two differed in a far decimal place, and one order in 80,000 came out 0.01 off. The test
caught it.

### Which number is "sales"

`item_total_value` in the fact and `total_order_value` in `obt_orders`: item prices plus
freight. `total_payment_value` is what the payment records say, and it is not the same
thing: of the 79,779 landed orders that have both, the two differ on 468, and by more
than a cent on 259 (instalment interest, vouchers, rounding).
Use the payment columns for questions about payment methods.

Neither table filters by status. Items of canceled and unavailable orders are in the
fact; the example queries exclude them where a "sales" figure is wanted.

### Missing things

| Case | What happens |
|------|--------------|
| Order with no items (670 landed, 775 in the full dataset) | No row in the fact. In `obt_orders` with `has_items = false`, `item_count = 0`, amounts null |
| Order with no payment (1) | `has_payment = false`, `payment_count = 0`, amounts null; allocation null in the fact |
| Order with no review (669 landed, 768 full) | `has_review = false`, `review_count = 0`, score null |
| Not delivered, canceled, unavailable | In both tables, with their status. `delivered_date` and the delivery measures are null |
| Customer, product or seller missing from its dimension | The fact row points at the **unknown member** |

**Counts are 0 and amounts are null** for a missing part. An order with no items has
zero items, which is a fact; it has no basket value, which is not zero. The difference
shows in averages: `avg()` skips nulls, so "average order value" is over orders that
have a basket, and canceled orders with nothing in them do not drag it down. Sums come
out the same either way.

**The unknown member.** `dim_customer`, `dim_product` and `dim_seller` each carry one
extra row with key `'-1'` and `'unknown'` attributes
([macros/unknown_key.sql](../macros/unknown_key.sql)). A fact row whose natural id has
no match points there instead of holding a null key or being dropped by an inner join,
so the sale stays in every total and appears under "unknown", where it gets noticed.
No fact row uses it today; a test warns if one ever does. It is a different thing from
`product_category = 'unknown'`, which is a real product (610 of them) whose category is
missing in the source.

When it can fire at all: bronze and staging have `relationships` tests saying every
item's product and seller and every order's customer record exist. A plain `dbt build`
runs those first and skips everything downstream of a failed test, so the marts are
not rebuilt on broken data and the unknown member is never reached. It comes into play
only when the marts are built without those tests (`dbt build --select marts`,
`dbt run`), and in Phase 5, when an incremental run can meet a fact row before its
dimension row. It is a safety net for those runs.

**`delivered_date` is a nullable key**, not an unknown member. "Not delivered yet" is
not a day on the calendar, and a null lets `count(delivered_date)` and
`avg(days_to_deliver)` do the right thing. 2,151 item rows have none. A `relationships`
test skips nulls, so it checks every date that is present.

### Addresses

- **Join on the zip prefix, never on the city name.** City strings do not match across
  tables.
- **City and state for reporting come from the zip prefix**, when the prefix is in the
  geolocation lookup; otherwise the value on the record is kept. This applies to
  `dim_seller`, `dim_customer` and `obt_orders`. The values as silver has them are kept
  next to it in the `_as_given` columns.
  - Sellers: the typed state disagrees with the zip's state for **35 sellers** (most
    typed SP) and the city string for 105. **"Sales by seller state" uses
    `dim_seller.seller_state`**, the corrected one. 7 sellers are not in the lookup and
    keep what they typed.
  - Customers: no state changes; 150 people get the lookup's spelling of their city.
    216 people have a prefix that is not in the lookup.
- **A person's address is the one on their most recent order** (`dim_customer`). Each
  order's own destination is on `obt_orders`. For 209 landed orders the order's zip
prefix is not the person's latest one, and for 29 the state differs. Use
  `obt_orders.customer_state` for "sales by destination", `dim_customer` for "where do
  customers live".
- Positions (`latitude`, `longitude`) are medians per prefix and rough where a prefix
  has few points: fine for a map, not for distances.

### Current attributes only

Sellers and products show what they are **now**. Every sale of a re-categorised product
is reported under its new category, including sales made before the change (20 sellers
and 30 products were changed by the simulated batch). Phase 5 adds history.

## Materialization and contracts

All six models are **tables**. A mart is read many times and built once per run, so
the work belongs at build time: as views, every dashboard query would re-run the casts,
aggregations and window functions underneath. The cost is that a table is as fresh as
the last build and is rewritten in full each time, which takes seconds at this size.
The fact becomes incremental in Phase 5.

All six have an **enforced contract**: the YAML lists every column with its type, and
dbt refuses to build the table if the SQL returns something else. It was tried: with
`is_weekend` changed to an integer, the build stopped with "data type mismatch" and the
existing table was left untouched. What that protects is the interface dashboards
depend on: a `timestamp_ntz` quietly turned into a zone-dependent `timestamp`, a
decimal widened by a sum, a renamed column. Tests cannot do this, because they run
after the table has been replaced.

Two limits of a contract, both met in this phase:

- **It checks types, not values.** `dim_date.quarter_start_date` was first written with
  `trunc(date_day, 'Q')`. `'Q'` is not a unit Databricks knows, and `trunc` answers an
  unknown unit with null instead of an error: the column was a `date`, as promised, and
  null on every row. The contract passed. The fix is `'QUARTER'`; the guard is a
  `not_null` test on every calendar attribute and
  [tests/dim_date__known_dates.sql](../tests/dim_date__known_dates.sql), which compares
  four days with values worked out by hand.
- **`not_null` is enforced after the table is replaced, not before.** dbt-databricks
  (1.13.1) runs `create or replace table ... as select` first and
  `alter table ... set not null` afterwards. Tried on a throwaway model: when the new
  data had a null in a `not_null` column, the ALTER failed and dbt reported an error,
  but the table already held the new rows, null included, and had lost its `not_null`
  and primary key constraints. So a wrong type stops the build before anything is
  written, and a null does not. What limits the damage: in a `dbt build` the failed
  model's tests and everything downstream are skipped. To recover, fix the cause and
  build again, or put the previous data back with Delta time travel
  (`describe history <table>` lists the versions, `restore table <table> to version as
  of <n>` restores one). The restore was not tried here; whether it also brings the
  constraints back is unverified, and the next successful build re-creates them anyway.

## Tests

`dbt build --select marts` runs 92 tests on the six models:

| Kind | What it proves |
|------|----------------|
| `unique` + `not_null` on every key; `unique_combination_of_columns` on the fact | Each model has the grain it claims |
| `relationships`, from every fact key to its dimension, the fact's `order_id` to `obt_orders`, and the three date columns of `obt_orders` to `dim_date` | No orphan keys. The dates are tested at order grain too, because the fact has no rows for the 670 orders without items |
| `equal_rowcount`: fact = staging items; `obt_orders` = staging orders | No join multiplied or dropped a row |
| `row_count_matches`: each dimension = its parent + 1 | Same, allowing for the unknown member ([tests/generic/row_count_matches.sql](../tests/generic/row_count_matches.sql)) |
| `sum_matches` on price, freight, payments, and item, payment and review counts | The totals survived, to the cent |
| The singular allocation test | Allocated payments add up per order |
| `sequential_values` on `dim_date` | The calendar has no gap |
| `not_null` on every `dim_date` attribute, and the known-dates singular test | The calendar's values are filled and right, which the contract cannot check |
| A warning-level check for unknown members in the fact | A missing dimension row gets noticed without failing the build |

## Reconciliation with silver

Landed data (through 2018-05), 4 December 2026:

| Measure | Silver (staging) | `fct_order_items` | `obt_orders` |
|---------|-----------------:|------------------:|-------------:|
| Orders | 80,450 | 79,780 (those with items) | 80,450 rows |
| Item rows | 91,231 | 91,231 rows | 91,231 (sum of `item_count`) |
| Item price, BRL | 10,976,180.84 | 10,976,180.84 | 10,976,180.84 |
| Freight, BRL | 1,782,492.33 | 1,782,492.33 | 1,782,492.33 |
| Price + freight, BRL | 12,758,673.17 | 12,758,673.17 | 12,758,673.17 |
| Payment rows | 84,242 | | 84,242 (sum of `payment_count`) |
| Payment value, BRL | 12,890,996.34 | 12,761,268.49 allocated | 12,890,996.34 |
| Review rows | 80,302 | | 80,302 (sum of `review_count`) |

The payment line adds up: 12,761,268.49 allocated to items + 129,727.85 paid on orders
with no items = 12,890,996.34.

In `obt_orders`: 77,869 orders delivered, 77,867 with delivery measures, 5,862 late,
79,781 reviewed. All match silver.

## Example queries

Written for the `gold` schema; on the `dev` target the schema is `dev_gold`. The
results are from the landed data.

### 1. Sales by month

```sql
select
    purchase_month,
    count(*) as orders,
    sum(total_order_value) as sales_brl,
    round(avg(total_order_value), 2) as avg_order_value_brl
from gold.obt_orders
where order_status not in ('canceled', 'unavailable')
group by purchase_month
order by purchase_month
```

| purchase_month | orders | sales_brl | avg_order_value_brl |
|----------------|-------:|----------:|--------------------:|
| 2017-01-01 | 787 | 136,943.46 | 174.01 |
| 2017-06-01 | 3,205 | 499,652.24 | 155.90 |
| 2017-11-01 | 7,423 | 1,172,191.68 | 157.96 |
| 2017-12-01 | 5,620 | 861,526.77 | 153.35 |
| 2018-03-01 | 7,168 | 1,152,656.99 | 160.81 |
| 2018-05-01 | 6,833 | 1,145,686.46 | 167.67 |

(6 of 20 months shown.) November 2017 is Black Friday.

### 2. Delivery delays

```sql
select
    purchase_month,
    count_if(has_delivery_measures) as measured_orders,
    round(avg(days_to_deliver), 1) as avg_days_to_deliver,
    round(avg(case when has_delivery_measures then estimated_days_to_deliver end), 1)
        as avg_days_promised,
    count_if(is_late) as late_orders,
    round(100 * count_if(is_late) / count_if(has_delivery_measures), 1) as late_pct
from gold.obt_orders
group by purchase_month
having count_if(has_delivery_measures) > 0
order by purchase_month
```

| purchase_month | measured_orders | avg_days_to_deliver | avg_days_promised | late_orders | late_pct |
|----------------|----------------:|--------------------:|------------------:|------------:|---------:|
| 2017-08-01 | 4,193 | 11.0 | 24.1 | 122 | 2.9 |
| 2017-11-01 | 7,288 | 15.1 | 23.2 | 904 | 12.4 |
| 2018-02-01 | 6,555 | 16.9 | 25.2 | 926 | 14.1 |
| 2018-03-01 | 7,003 | 16.2 | 22.7 | 1,328 | 19.0 |
| 2018-04-01 | 6,798 | 11.4 | 24.3 | 306 | 4.5 |
| 2018-05-01 | 6,749 | 11.3 | 23.5 | 443 | 6.6 |

The late rate divides by `has_delivery_measures`, not by all orders: only those orders
can be late or on time. `avg(days_to_deliver)` needs no filter, because the column is
null for unmeasured orders and `avg()` skips nulls. `estimated_days_to_deliver` is
filled for EVERY order, so it is averaged inside a `case`: otherwise the days promised
would include orders that were never delivered, and the two averages would describe
different sets of orders. Over all landed months: 5,862 late of 77,867 measured, 7.5%.

By destination state (`group by customer_state`): SP 9.3 days and 4.4% late, RJ 16.5
days and 14.0%, BA 20.4 days and 13.9%.

### 3. Review scores

```sql
select
    review_score,
    count(*) as orders,
    round(100 * count(*) / sum(count(*)) over (), 1) as pct_of_reviewed
from gold.obt_orders
where has_review
group by review_score
order by review_score
```

| review_score | orders | pct_of_reviewed |
|-------------:|-------:|----------------:|
| 1 | 9,791 | 12.3 |
| 2 | 2,623 | 3.3 |
| 3 | 6,825 | 8.6 |
| 4 | 15,542 | 19.5 |
| 5 | 45,000 | 56.4 |

Average score 4.04 over 79,781 reviewed orders. Reviews and delays in one query, which
is what the wide table is for:

```sql
select
    is_late,
    count(*) as reviewed_orders,
    round(avg(review_score), 2) as avg_review_score
from gold.obt_orders
where has_review and has_delivery_measures
group by is_late
```

On time: 4.27 (71,579 orders). Late: 2.20 (5,725 orders).

### 4. The star: sales by product category

Anything about products or sellers needs the fact and a dimension:

```sql
select
    p.product_category,
    count(*) as items_sold,
    sum(f.item_total_value) as sales_brl,
    sum(f.allocated_payment_value) as paid_brl
from gold.fct_order_items as f
inner join gold.dim_product as p
    on f.product_key = p.product_key
where f.order_status not in ('canceled', 'unavailable')
group by p.product_category
order by sales_brl desc
limit 5
```

| product_category | items_sold | sales_brl | paid_brl |
|------------------|-----------:|----------:|---------:|
| health_beauty | 7,123 | 1,053,255.54 | 1,053,163.51 |
| watches_gifts | 4,545 | 1,016,980.39 | 1,017,076.01 |
| bed_bath_table | 9,043 | 1,008,042.82 | 1,008,525.53 |
| sports_leisure | 7,227 | 967,144.33 | 967,240.21 |
| computers_accessories | 6,532 | 901,327.10 | 901,441.66 |

An inner join is safe here because every fact key exists in its dimension (the unknown
member guarantees it, and the `relationships` tests check it).

### 5. One date dimension, two roles

```sql
select
    purchased.month_label as purchase_month,
    delivered.month_label as delivery_month,
    count(*) as items
from gold.fct_order_items as f
inner join gold.dim_date as purchased
    on f.purchase_date = purchased.date_day
inner join gold.dim_date as delivered
    on f.delivered_date = delivered.date_day
where purchased.month_label = '2018-03'
group by purchased.month_label, delivered.month_label
order by delivery_month
```

Items bought in March 2018 were delivered in March (4,080), April (3,729), May (201)
and June (7). The inner join on `delivered_date` leaves out items not delivered; a left
join would keep them with a null delivery month.

## What Phase 5 needs to know

1. **Incremental fact: three watermarks, not one.** A fact row is built from items,
   orders and payments, and each bronze table is loaded by its own statement. In the
   landed data no item row shares its `_ingested_at` with its order, and the payment row
   is the latest of the three for all but 3 rows. The fact carries
   `_items_ingested_at`, `_orders_ingested_at` and `_payments_ingested_at` so that each
   source can be filtered against its own maximum, plus `_ingested_at` (the latest of
   them) as "when this row last changed". A single filter on `_ingested_at` against
   the items table would miss a payment that lands after its items.
2. **The allocation works per order.** It uses window functions over all items of an
   order, so an incremental run must reprocess **whole orders**: select the `order_id`s
   touched by any new item, order or payment row, and rebuild all their items. The
   unique key for the merge is `order_item_key`.
3. **A contract needs a decision on schema changes.** With `contract: enforced`, an
   incremental model must set `on_schema_change` (`append_new_columns` or `fail`).
4. **Type 2 dimensions.** Give `dim_seller` and `dim_product` `valid_from`, `valid_to`
   and `is_current`, change the key to a hash of the natural id and `valid_from`, and
   change the two joins in `fct_order_items` to add the validity condition. The fact's
   columns and its `relationships` tests stay as they are. Things that will break and
   need an answer:
   - the `unique` tests on `seller_id` and `product_id` in the dimensions (they must
     become "unique among current rows");
   - `row_count_matches ... added_rows: 1` on those two dimensions;
   - the unknown member needs a validity range that covers every date.
5. **The open point from silver still stands**: a dbt snapshot dates a version by when
   the snapshot ran (2026), while the sales are from 2016 to 2018. A join on "version
   valid on the purchase date" finds nothing unless the first version is treated as
   valid from the beginning of time, or change batches are given simulated effective
   dates. See "What gold needs to know", item 8, in [SILVER.md](SILVER.md).
6. **`dim_customer` changes with every load**: `order_count`, the purchase dates and
   the address are recomputed from all landed orders. It stays a full rebuild.
7. **`obt_orders` carries four watermarks** (orders, items, payments, reviews) for the
   same reason, if it is ever made incremental. At 100k rows a full rebuild is simpler.
8. **A late-arriving dimension version is not picked up by any watermark.** Once the
   fact is incremental, it only reprocesses orders with new item, order or payment
   rows. If a seller version arrives later with an effective date in the past, the fact
   rows sold under it are old rows: they keep pointing at the previous version's key,
   and nothing flags them. The incremental logic needs a second trigger (orders whose
   seller or product gained a version since the last run) or a periodic full refresh.
9. **Changing the key definition changes every key.** When `seller_key` and
   `product_key` become a hash of the natural id and `valid_from`, every existing value
   changes, including for sellers that never changed. The incremental fact needs one
   full refresh at that cut-over, or its old rows point at keys that no longer exist.
   Make `valid_from` a `date` or `timestamp_ntz`: the hash is taken over the value cast
   to text, and a plain `timestamp` cast to text depends on the session's time zone, so
   the same version would hash differently in two sessions.
10. **ISO weeks.** `dim_date.iso_week_number` must be grouped with `iso_year_number`,
    not `year_number`; `week_start_date` is the simpler choice.
11. **`dim_date` ends on 2020-12-31.** The held-back months fit: in the full CSVs the
    last purchase is 2018-10-17, the last delivery 2018-10-17 and the last promised date
    2018-11-12 (checked locally, not on the warehouse). The `relationships` tests fail
    if a date ever falls outside the calendar.
12. **Linting models that use package macros** relies on
    [sqlfluff_libs/dbt_utils.py](../sqlfluff_libs/dbt_utils.py), a stand-in for
    `generate_surrogate_key`. A model that calls another `dbt_utils` macro in its SQL
    needs a stand-in added there (macros used only in YAML tests do not).
