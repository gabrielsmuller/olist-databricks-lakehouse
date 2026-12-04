# Gold: the star schema and the wide orders table

Gold is the third layer of the medallion design, and the one people query. Silver made
the data trustworthy; gold arranges it for analysis. It holds two things, both in the
`gold` schema (`dev_gold` on the `dev` target):

- a **star schema**: one fact table of sold items, surrounded by four dimensions,
  two of which (sellers and products) keep **history**;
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

That builds the six tables and runs their 104 tests, in about a minute on the 2X-Small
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

**Type 1 and type 2 dimensions.** What to do when a described thing changes (a seller
moves). *Type 1* overwrites: one row per seller, always the present address, and every
past sale moves with it. *Type 2* keeps history: one row per *version* of the seller,
each with the dates it was valid between, and a sale points at the version in force
when it was made. `dim_seller` and `dim_product` are type 2; see
[History: type 2 dimensions](#history-type-2-dimensions).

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
        string product_key PK "one per version"
        string product_id "natural key, repeats"
        date valid_from
        date valid_to
        boolean is_current
        string product_category "English"
    }
    dim_seller {
        string seller_key PK "one per version"
        string seller_id "natural key, repeats"
        date valid_from
        date valid_to
        boolean is_current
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
| `dim_product` | **version** of a product, plus an unknown row | 32,982 (32,951 products, 30 of them with two versions) | `int_products__versioned` |
| `dim_seller` | **version** of a seller, plus an unknown row | 3,116 (3,095 sellers, 20 of them with two versions) | `int_sellers__versioned`, geolocation lookup |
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
| `dim_product.product_key` | `product_id`, `valid_from` |
| `dim_seller.seller_key` | `seller_id`, `valid_from` |

Why have them:

- **A natural id does not identify a row of a type 2 dimension.** A seller who moved has
  two rows with the same `seller_id`. The key is a hash of `seller_id` and `valid_from`,
  one per version, so a fact row can point at one precise version. This is what the
  surrogate key was introduced for in Phase 4, when the natural ids were still unique:
  the dimensions became type 2 in Phase 5a and the fact's `seller_key` and `product_key`
  kept their names and types. Queries that join on them did not change.
- **What the key means did change.** `seller_key` used to identify a seller; it now
  identifies one *version* of a seller. A seller with sales on two versions appears
  under two keys, so `count(distinct seller_key)` counts versions that sold, not
  sellers, and will over-count once sales land on both sides of a change (it does not
  yet: no landed sale is on a second version). To count sellers or products, count the
  natural id, which is on the fact: `count(distinct seller_id)`,
  `count(distinct product_id)`.
- **A hash is deterministic.** It is computed from the row, so it is the same on every
  run and in dev, CI and prod, and tables can be rebuilt in any order. A counter
  (1, 2, 3...) depends on insertion order and differs between environments.
  `valid_from` is a `date` for the same reason: the hash is taken over the value written
  as text, and the text of a `timestamp` depends on the session's time zone.

**The fact reads its keys from the dimensions.** `fct_order_items` joins each dimension
on the natural id and takes the dimension's key; it does not compute the hash a second
time. Only the dimension decides what its key is. For the two type 2 dimensions the join
has a second condition, "the purchase date falls within the version's validity"
(see [the point-in-time join](#the-point-in-time-join)). The natural ids
(`customer_unique_id`, `product_id`, `seller_id`) are also carried on the fact, for
tracing and for reaching the current version.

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
([macros/unknown_key.sql](../macros/unknown_key.sql)). In the two type 2 dimensions it
is valid over all of time and current, like any seller that never changed. A fact row whose natural id has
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
`dbt run`), and in Phase 5b, when an incremental run can meet a fact row before its
dimension row. It is a safety net for those runs. With type 2 dimensions a sale would
also land there if its seller's versions left a gap on the purchase date, or if the
purchase date were null; the range tests on the dimensions and the `not_null` test on
`purchase_date` fail first.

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

## History: type 2 dimensions

Sellers move and products get re-categorised (here, through the simulated change
batches: 20 sellers and 30 products so far). `dim_seller` and `dim_product` keep every
version, so a sale is reported with the attributes its seller and product had **on the
day of the sale**. This is a *slowly changing dimension of type 2*, SCD2 for short.

### What a versioned dimension looks like

```sql
select seller_key, seller_id, valid_from, valid_to, is_current, seller_city, seller_state
from gold.dim_seller
where seller_id = 'ccc4bbb5f32a6ab2b7066a4130f114e3'
order by valid_from
```

| seller_key | seller_id | valid_from | valid_to | is_current | seller_city | seller_state |
|------------|-----------|------------|----------|------------|-------------|--------------|
| 959da963... | ccc4bbb5... | 1900-01-01 | 2018-06-01 | false | curitiba | PR |
| 47502d0f... | ccc4bbb5... | 2018-06-01 | 9999-12-31 | true | guarulhos | SP |

Three columns carry the history:

- **`valid_from`**: the first day the version is valid, included.
- **`valid_to`**: the day the next version takes over, **not** included. A version is
  valid for dates `d` with `valid_from <= d < valid_to`. Because one version ends on
  the very date the next begins, the versions of an id touch without overlapping and
  without a gap: every date belongs to exactly one version. Had both ends been included
  (`between`), a sale on 2018-06-01 would match both rows and be counted twice.
- **`is_current`**: true on the version in force now; exactly one per id.

Two made-up dates bound the ranges
([macros/scd2_dates.sql](../macros/scd2_dates.sql)):

- **1900-01-01 on an id's first version.** Bronze does not say since when a seller has
  had its original address, so the first version is taken as true "for as long as we
  know", which must be before the first sale (2016-09-04).
- **9999-12-31 on the current version**, not null. The fact's join compares the
  purchase date with both ends; a comparison with null is never true, so a null
  `valid_to` would need `coalesce` in every query that touches it. A date also lets the
  column be `not_null` and lets "no gap" be tested as "this `valid_to` equals the next
  `valid_from`". The price: it is a placeholder. Do not display it or subtract from it;
  filter on `is_current`.

### Where the versions come from

Bronze is append-only: a change batch adds a row for a changed seller and leaves the
old row in place. So bronze already *is* the history, and silver only has to arrange it:

| Model | What it does |
|-------|--------------|
| `stg_olist__seller_versions`, `stg_olist__product_versions` | Every bronze row, cleaned, with `change_batch_number` read from the landing file's name (0 for the first load) |
| `stg_olist__sellers`, `stg_olist__products` | The newest row per id: current state. Unchanged columns and tests; they now select from the models above, so the cleaning rules exist once |
| `change_batches` (a seed) | The effective date of each change batch |
| `int_sellers__versioned`, `int_products__versioned` | One row per version with `valid_from`, `valid_to`, `is_current`. The product model also resolves the English category, per version |
| `int_products__with_category` | The current rows of `int_products__versioned` |

A **seed** is a small CSV kept in the repository ([seeds/](../seeds/)) and loaded as a
table by `dbt seed` or `dbt build`. It suits reference data that people decide, and a
change to it goes through a pull request like code.

### Effective dating

A version needs the date the change took effect **in the business**. Bronze only knows
when the row **arrived**: `_ingested_at`, in December 2026. The sales are from 2016 to
2018. A version dated by its arrival would begin eight years after the last sale, and no
sale would ever fall under it. The two times answer different questions and must not be
mixed:

| | Question it answers | Here |
|---|---|---|
| Effective (business) time | Since when is this true in the real world? | `valid_from`, `valid_to` |
| Load (system) time | When did the warehouse learn it? | `_ingested_at`, and a snapshot's `dbt_valid_from` |

The source carries no effective date (the changes are synthetic), so
[seeds/change_batches.csv](../seeds/change_batches.csv) states one per batch:

| batch_number | effective_date |
|-------------:|----------------|
| 1 | 2018-06-01 |

**The rule for choosing the date:** the first day of the month after the latest purchase
month landed in bronze when the batch is applied. Batch 1 was applied with orders
through 2018-05 landed, hence 2018-06-01. A change dated this way never reaches back
into sales that are already in the fact table.

**A back-dated change needs a full refresh of the fact.** If a batch is given a date
earlier than sales that are already loaded, those sales should move to the new version.
While the fact is rebuilt in full on every run (today) that happens by itself. Once the
fact is incremental (Phase 5b) it does not: old fact rows are not reprocessed, they keep
the key of the version that used to be valid, and nothing fails. After a back-dated
batch, run `dbt build --full-refresh --select fct_order_items+`.

Guards: the batch numbers in bronze and in the seed must be the same set
([tests/change_batches__match_bronze_batches.sql](../tests/change_batches__match_bronze_batches.sql);
a `relationships` test on each staging version model checks the bronze-to-seed direction
as well). Without a seed row a batch's versions would have no `valid_from`, and the
version before each would stay open-ended and overlap the next. Effective dates must
increase with the batch number
([tests/change_batches__effective_dates_increase.sql](../tests/change_batches__effective_dates_increase.sql)).

### The point-in-time join

`fct_order_items` finds its `seller_key` and `product_key` with a join of two parts:

```sql
left join dim_seller
    on  item.seller_id = dim_seller.seller_id
    and purchase_date >= dim_seller.valid_from
    and purchase_date <  dim_seller.valid_to
```

Because the versions of an id cover every date exactly once, the join picks exactly one
row and cannot multiply items. The key it stores names one precise version, so every
later query joins fact to dimension on plain key equality, with no date logic.

Both ways of getting this wrong were tried on the landed data, by editing the model and
building it:

| Mistake | What happens | Tests that fail |
|---------|--------------|-----------------|
| Leave the date condition out | Items of changed sellers and products are repeated once per version: 611 extra rows | 8, among them the row count, both uniqueness tests, the three `sum_matches`, the allocation test and the key-validity test |
| Replace it with `is_current` | No extra rows, every total still matches, every key exists. 609 fact rows silently sit on the present version | **Only** [fct_order_items__keys_are_valid_on_purchase_date](../tests/fct_order_items__keys_are_valid_on_purchase_date.sql) |

The second row is why that test exists: a type 2 dimension joined on `is_current` is a
type 1 dimension, and no count or total can tell.

### Current attributes, when you want them

"As it was when sold" is the default because the fact's keys point at versions. For "as
it is today", join on the natural id and filter the dimension to its current rows:

```sql
-- every sale under the category its product has TODAY
select
    p.product_category,
    count(*) as items_sold,
    sum(f.item_total_value) as sales_brl
from gold.fct_order_items as f
inner join gold.dim_product as p
    on f.product_id = p.product_id
    and p.is_current
where f.order_status not in ('canceled', 'unavailable')
group by p.product_category
order by sales_brl desc
limit 5
```

| product_category | items_sold | sales_brl |
|------------------|-----------:|----------:|
| health_beauty | 7,123 | 1,053,255.54 |
| watches_gifts | 4,545 | 1,016,980.39 |
| bed_bath_table | 9,043 | 1,008,042.82 |
| sports_leisure | 7,227 | 967,144.33 |
| computers_accessories | 6,532 | 901,327.10 |

These are exactly the figures the type 1 dimension gave before Phase 5a. `is_current`
guarantees one row per id (tested), so this join cannot multiply rows either. Never join
on the natural id **without** the filter: a changed product would match twice.

`obt_orders` is not affected. It is at order grain and has no seller or product column
(an order can have several of each), so there is nothing in it to show "as of the
sale". Its customer address was already the address on the order itself.
`dim_customer` stays type 1: it shows the person's latest address by design.

### History, demonstrated

Product `b1bd2eeb...` was re-categorised by batch 1 from `sports_leisure` to
`home_appliances_2`, effective 2018-06-01:

```sql
select
    sold.product_category as category_when_sold,
    today.product_category as category_today,
    min(f.purchase_date) as first_sale,
    max(f.purchase_date) as last_sale,
    count(*) as items,
    sum(f.item_total_value) as sales_brl
from gold.fct_order_items as f
inner join gold.dim_product as sold
    on f.product_key = sold.product_key
inner join gold.dim_product as today
    on f.product_id = today.product_id
    and today.is_current
where f.product_id = 'b1bd2eebcf90443f4f17e71bb89468a2'
group by all
```

| category_when_sold | category_today | first_sale | last_sale | items | sales_brl |
|--------------------|----------------|------------|-----------|------:|----------:|
| sports_leisure | home_appliances_2 | 2018-03-15 | 2018-05-01 | 5 | 234.95 |

Under the type 1 dimension those five items were reported as `home_appliances_2`, a
category the product did not have when any of them was sold.

Over all changed ids, in the landed data (purchases through 2018-05):

| | Fact rows on the old version | BRL | Fact rows on the new version |
|---|---:|---:|---:|
| 30 re-categorised products | 38 | 4,365.96 | 0 |
| 20 moved sellers | 571 | 108,245.03 | 0 |

For 285 of those 571 seller rows (80,686.01 BRL) the seller's state then differs from
its state today, so "sales by seller state" changed by that much; the largest move is
68,801.74 BRL that was reported under SP and is now under PR, where the sellers were.

**Only the "before" side exists in the warehouse so far**, because the change takes
effect on 2018-06-01 and the months from 2018-06 on are held back. The "after" side was
computed on the full CSVs with a local script, applying the same rule (purchase date
on or after 2018-06-01 goes to the new version):

| | Before 2018-06-01 | From 2018-06-01 |
|---|---:|---:|
| Product `b1bd2eeb...` | 5 items, 234.95 BRL, `sports_leisure` | 2 items in 2018-06, 96.34 BRL, `home_appliances_2` |
| All 30 re-categorised products | 38 items, 4,365.96 BRL | 10 items, 1,590.31 BRL |
| All 20 moved sellers | 571 items, 108,245.03 BRL | 123 items, 20,659.73 BRL |

The "before" column of the CSV computation equals the warehouse figures above to the
cent. 9 of the 20 sellers and 2 of the 30 products have sales on both sides of the
date; the others sold only before it or only after it. The warehouse will show the
split once Phase 5b lands 2018-06.

### dbt snapshots, and why the dimensions are not built on them

A **snapshot** is dbt's built-in way to produce a type 2 table, and the conventional
technique for a source that only shows its present state, such as an application
database whose rows are updated in place. Each run compares the source (one row per id)
with what the snapshot table already holds: an id whose row changed gets its old
version closed (`dbt_valid_to` is set) and the new one inserted. dbt adds
`dbt_valid_from`, `dbt_valid_to`, `dbt_scd_id` and `dbt_updated_at`. Unlike a model, a
snapshot table is never rebuilt: it accumulates.

Two snapshots are defined in [snapshots/_snapshots.yml](../snapshots/_snapshots.yml),
`snap_sellers` and `snap_products`, over the current-version staging models. They use
the **timestamp** strategy on `_ingested_at`: a row counts as changed when its
`_ingested_at` is newer than the one the snapshot holds. The alternative, **check**,
compares a list of columns and dates the change by the time the snapshot ran; it is for
sources with no trustworthy "updated at". Here every bronze row is stamped on arrival
and a change arrives as a new row, so the stamp moves exactly when a version changes.

They are kept **side by side** with the bronze-derived history and are not the source
of the dimensions, for two reasons:

1. **A snapshot only holds what it was running to see.** Every environment here starts
   empty: CI will build each pull request into fresh schemas, and prod's first build is
   fresh too. A fresh snapshot has one version per id, the current one. Dimensions built
   on it would have no history in CI and prod and some in dev: the same code producing
   different tables. This is visible now: the dev snapshots were first run after batch 1
   landed, and hold 3,095 sellers and 32,951 products with one version each, while
   bronze gives 20 and 30 of them two.
2. **A snapshot dates versions by load time** (2026), which is the wrong clock for
   sales made in 2018, as explained under [Effective dating](#effective-dating).

A snapshot would be the right source if bronze overwrote rows instead of appending
them; then nothing else would remember the old values.

A generic test,
[snapshot_agrees_with_versions](../tests/generic/snapshot_agrees_with_versions.sql),
ties the two together: every snapshot row must pair with a bronze version of the same
id and load time and hold the same attribute values, a row the snapshot calls current
must be bronze's newest, and a closed row must have been closed by a later bronze
version. It does not require the snapshot to hold every version, because it cannot.

Each target has its own snapshot tables, through the same schema macro as the models:

| Target | Snapshot schema | Seed schema |
|--------|-----------------|-------------|
| `dev` | `dev_snapshots` | `dev_silver` |
| `ci` (with `DBT_CI_SCHEMA=ci_pr42`) | `ci_pr42_snapshots` | `ci_pr42_silver` |
| `prod` | `snapshots` | `silver` |

(Resolved with `dbt ls --resource-type snapshot seed --output json --target <name>`.)

To see a snapshot capture a change: run `dbt snapshot`, apply a change batch, run
`dbt snapshot` again. That has not happened yet in dev (batch 1 came first); Phase 5b
applies batch 2 and will show it.

## Materialization and contracts

All six models are **tables**. A mart is read many times and built once per run, so
the work belongs at build time: as views, every dashboard query would re-run the casts,
aggregations and window functions underneath. The cost is that a table is as fresh as
the last build and is rewritten in full each time, which takes seconds at this size.
The fact becomes incremental in Phase 5b.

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

`dbt build --select marts` runs 104 tests on the six models:

| Kind | What it proves |
|------|----------------|
| `unique` + `not_null` on every key; `unique_combination_of_columns` on the fact | Each model has the grain it claims |
| `relationships`, from every fact key to its dimension, the fact's `order_id` to `obt_orders`, and the three date columns of `obt_orders` to `dim_date` | No orphan keys. The dates are tested at order grain too, because the fact has no rows for the 670 orders without items |
| `equal_rowcount`: fact = staging items; `obt_orders` = staging orders | No join multiplied or dropped a row |
| `row_count_matches`: each dimension = its parent + 1 | Same, allowing for the unknown member ([tests/generic/row_count_matches.sql](../tests/generic/row_count_matches.sql)). For the type 2 dimensions the parent is the model with one row per version |
| `dbt_utils.mutually_exclusive_ranges` (`gaps: not_allowed`, per id) on both type 2 dimensions | The versions of a seller or product do not overlap and leave no gap |
| `validity_covers_all_time` ([tests/generic/validity_covers_all_time.sql](../tests/generic/validity_covers_all_time.sql)) | Per id: the first version starts at 1900-01-01, the last ends at 9999-12-31, and exactly one row is current |
| `unique` on `seller_id` and `product_id` with `where: is_current` | One current row per id |
| `is_latest_version_of` on the `int_*__versioned` models with `where: is_current` | The two definitions of "current" agree: the row with the highest batch number (`is_current`) is the row that arrived last (what `stg_olist__sellers` and the snapshots use) |
| [tests/change_batches__match_bronze_batches.sql](../tests/change_batches__match_bronze_batches.sql) | Every change batch in bronze has an effective date in the seed, and the reverse |
| [tests/order_items__match_exactly_one_dimension_version.sql](../tests/order_items__match_exactly_one_dimension_version.sql) | Every sold item finds exactly one seller version and one product version on its purchase date |
| [tests/fct_order_items__keys_are_valid_on_purchase_date.sql](../tests/fct_order_items__keys_are_valid_on_purchase_date.sql) | The fact's keys point at the right id's version, valid on the purchase date. The one test that fails if the range join is replaced by `is_current` |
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

**Before and after the type 2 change (Phase 5a).** The range join must not add, drop or
alter a fact row; only the two keys may change. Measured on `dev_gold.fct_order_items`
immediately before and after the rebuild:

| Measure | Before (type 1) | After (type 2) |
|---------|----------------:|---------------:|
| Rows | 91,231 | 91,231 |
| Item price, BRL | 10,976,180.84 | 10,976,180.84 |
| Freight, BRL | 1,782,492.33 | 1,782,492.33 |
| Price + freight, BRL | 12,758,673.17 | 12,758,673.17 |
| Allocated payment, BRL | 12,761,268.49 | 12,761,268.49 |
| Distinct `seller_key` | 2,559 | 2,559 |
| Rows on an unknown member | 0 | 0 |
| Rows on a non-current seller version | (none exist) | 571 |
| Rows on a non-current product version | (none exist) | 38 |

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

Anything about products or sellers needs the fact and a dimension. Joined on the key,
each sale is reported under the category its product had **when it was sold**:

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
| health_beauty | 7,125 | 1,053,350.59 | 1,053,258.56 |
| watches_gifts | 4,545 | 1,016,980.39 | 1,017,076.01 |
| bed_bath_table | 9,046 | 1,008,710.24 | 1,009,192.95 |
| sports_leisure | 7,229 | 967,099.98 | 967,195.86 |
| computers_accessories | 6,535 | 901,844.92 | 901,959.48 |

An inner join is safe here because every fact key exists in its dimension (the unknown
member guarantees it, and the `relationships` tests check it). It also cannot multiply
rows, although `product_id` repeats in the dimension: `product_key` is unique.

These figures differ slightly from the ones this document showed when `dim_product` was
type 1 (health_beauty was 7,123 items and 1,053,255.54), because 38 items of the 30
re-categorised products are now counted under the category they were sold in. The
current-state query under [Current attributes](#current-attributes-when-you-want-them)
returns the old figures exactly.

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

## What Phase 5b needs to know

Phase 5 was split. **5a** (done) made sellers and products type 2 and added the
snapshots. **5b** makes the fact incremental, lands a held-back month, applies change
batch 2, and adds unit tests, source freshness and the docs site.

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
4. **Order of operations for the next load, and the date for batch 2.** Follow the rule
   in [Effective dating](#effective-dating): land 2018-06 first, then apply change
   batch 2 and add `2,2018-07-01` to `seeds/change_batches.csv`. Checked on the full
   CSVs: with that date 10 of batch 2's 20 sellers and 4 of its 30 products have sales
   on both sides (388 items before and 59 after for the sellers, 109 and 10 for the
   products). `2018-08-01` also works (7 sellers, 2 products); `2018-09-01` shows
   nothing, because only 20 orders exist after August. Batches 1 and 2 share no id, so
   no seller or product gets three versions from them. Forgetting the seed row fails
   the `relationships` test on the staging version models.
5. **What landing 2018-06 does to batch 1.** Its versions become reachable: 37 items of
   moved sellers and 5 of re-categorised products bought in June 2018 will point at
   the versions valid from 2018-06-01 (from the CSVs: 123 and 10 once all months are
   in). No already-loaded fact row changes its key, because no landed sale is dated on
   or after 2018-06-01. The same holds for batch 2 if it is dated as in item 4.
6. **A dimension version dated in the past is not picked up by any watermark.** The
   incremental fact only reprocesses orders with new item, order or payment rows. If a
   batch is given an effective date earlier than sales already in the fact, those rows
   keep the previous version's key and no test on row counts or totals notices. The
   test `fct_order_items__keys_are_valid_on_purchase_date` does notice (it reads the
   stored fact), so the failure is loud; the fix is
   `dbt build --full-refresh --select fct_order_items+`. A second incremental trigger
   (orders whose seller or product gained a version since the last run) would remove
   the need, at the price of more logic; the dating rule makes it unnecessary for the
   planned batches.
7. **The first incremental run needs no special cut-over**, provided the fact is built
   once with `--full-refresh` when it becomes incremental: all `seller_key` and
   `product_key` values already changed in 5a (hash of id and `valid_from`).
8. **Dimensions stay full rebuilds.** They are small, and their keys are hashes of
   (id, `valid_from`), so a rebuild gives every existing version the same key again as
   long as its `valid_from` does not change. **Changing a date in the seed, earlier or
   later, gives that batch's versions new keys.** With a full-rebuild fact that is
   harmless. With an incremental fact, rows loaded earlier keep the old key, which no
   longer exists in the dimension: they are orphans. The key-validity test of item 6
   cannot see them, because it inner-joins the fact to the dimension and an orphan
   drops out of the join; the `relationships` tests on `seller_key` and `product_key`
   are what fails. The fix is the same full refresh of the fact. So the two cases have
   different guards: a new version dated in the past (item 6: the key exists, the date
   is wrong) is caught by the key-validity test; a moved seed date (the key is gone) by
   `relationships`.
9. **`dim_customer` changes with every load**: `order_count`, the purchase dates and
   the address are recomputed from all landed orders. It stays a full rebuild, type 1.
10. **`obt_orders` carries four watermarks** (orders, items, payments, reviews) for the
    same reason as the fact, if it is ever made incremental. At 100k rows a full
    rebuild is simpler.
11. **Snapshots.** `dbt build` runs them in DAG order; `dbt snapshot` runs them alone.
    Run them before applying batch 2 and again after, and the 20 sellers and 30 products
    should each gain a closed row and an open one. That has not been observed yet: the
    dev snapshots hold one version per id. A snapshot table is not rebuilt by
    `--full-refresh` of the models; dropping it loses what it observed.
12. **An item with a null purchase date** (an item whose order row is missing) matches
    no version and gets the unknown seller and product. The `not_null` constraint and
    test on `purchase_date` fail on it first. It cannot happen in a plain `dbt build`
    (bronze `relationships` tests), but an incremental run that meets items before their
    order could; decide whether such items wait for their order.
13. **Unit tests** are a good fit for the range join and the allocation: a few made-up
    rows for a seller with two versions and sales on the day before, the day of and the
    day after the change. The boundary was checked by hand on the warehouse in 5a
    (2018-05-31 gives the old version, 2018-06-01 the new one, an unknown id and a null
    date give `'-1'`); a unit test would make that permanent.
    **Carried over from the 5a review:** commit a test that protects the range-join
    boundary on both the seller and the product side (the day before an effective date
    gets the old version, the day itself the new one). No landed sale falls on an
    effective date today, so swapping `>=`/`<` for `>`/`<=` in the fact's join would
    pass every existing test.
14. **ISO weeks.** `dim_date.iso_week_number` must be grouped with `iso_year_number`,
    not `year_number`; `week_start_date` is the simpler choice.
15. **`dim_date` ends on 2020-12-31.** The held-back months fit: in the full CSVs the
    last purchase is 2018-10-17, the last delivery 2018-10-17 and the last promised date
    2018-11-12 (checked locally, not on the warehouse). The `relationships` tests fail
    if a date ever falls outside the calendar.
16. **Linting models that use package macros** relies on
    [sqlfluff_libs/dbt_utils.py](../sqlfluff_libs/dbt_utils.py), a stand-in for
    `generate_surrogate_key`. A model that calls another `dbt_utils` macro in its SQL
    needs a stand-in added there (macros used only in YAML tests do not). Jinja `for`
    blocks inside a generic test's SQL confuse sqlfluff's indentation rule; put the loop
    in a macro under `macros/` (see `all_columns_equal`).
