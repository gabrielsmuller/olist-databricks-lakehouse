# Silver: cleaned and conformed models

Silver is the second layer of the medallion design. Bronze holds the source exactly as
it arrived, every column a string. Silver is where that data becomes trustworthy: typed,
consistently named, one clearly stated grain per model, and every known trap in the raw
data resolved once, in one place, with a test that proves it.

It is built by dbt in two steps, both in the `silver` schema (`dev_silver` on the `dev`
target):

- **staging** (`models/staging/`, prefix `stg_`): one model per bronze table. Rename,
  cast, clean text. No joins, no business rules.
- **intermediate** (`models/intermediate/`, prefix `int_`): joins, aggregations and
  business rules that the gold layer will reuse.

## Run it

```powershell
. .\scripts\load-env.ps1
```

```powershell
dbt build --select staging intermediate
```

`dbt build` creates each model and runs its tests straight after, in dependency order;
a model whose tests fail stops everything that depends on it. On the 2X-Small warehouse
the whole layer takes about 90 seconds.

## The models

### Staging

| Model | Grain (one row per) | What it does beyond rename and cast |
|-------|---------------------|-------------------------------------|
| `stg_olist__orders` | order | Timestamps as `timestamp_ntz`; estimate as a date |
| `stg_olist__order_items` | (order, item number) | Money as `decimal(10, 2)` |
| `stg_olist__order_payments` | (order, payment sequence) | Money as `decimal(10, 2)` |
| `stg_olist__order_reviews` | (review, order) | Comments trimmed, empty to null |
| `stg_olist__customers` | `customer_id` (one per order, not per person) | City and state normalised |
| `stg_olist__seller_versions` | (seller, change batch): **every version** | City and state normalised; reads the batch number from the landing file's name |
| `stg_olist__sellers` | seller, **current version** | Keeps the latest row per seller from `stg_olist__seller_versions` |
| `stg_olist__product_versions` | (product, change batch): **every version** | Fixes the `lenght` typo; reads the batch number |
| `stg_olist__products` | product, **current version** | Keeps the latest row per product from `stg_olist__product_versions` |
| `stg_olist__geolocation` | raw point (no key) | City and state normalised; nothing removed |
| `stg_olist__product_category_name_translation` | Portuguese category name | Nothing |

### Intermediate

| Model | Grain (one row per) | Rows missing on purpose |
|-------|---------------------|-------------------------|
| `int_order_payments__aggregated_to_orders` | order with a payment | 1 order has no payment |
| `int_order_items__aggregated_to_orders` | order with an item | 775 orders have no items |
| `int_order_reviews__latest_per_order` | order with a review | 768 orders have no review |
| `int_orders__delivery_metrics` | order | None: same rows as `stg_olist__orders` |
| `int_sellers__versioned` | version of a seller (`seller_id`, `valid_from`) | None: same rows as `stg_olist__seller_versions` |
| `int_products__versioned` | version of a product (`product_id`, `valid_from`) | None: same rows as `stg_olist__product_versions` |
| `int_products__with_category` | product, current version | None: same rows as `stg_olist__products` |
| `int_customers__unique_customers` | person (`customer_unique_id`) with a landed order | People whose orders have not landed |
| `int_geolocation__collapsed_to_zip_prefix` | zip code prefix | 157 customer prefixes and 7 sellers' prefixes are not in the source |

"Missing" counts are for the full dataset. Every model in the third column must be
reached with a **left join** from orders (or from customers and sellers, for the
geolocation lookup), or the missing rows silently disappear from the result.

## Rules and why

### Types

- **Timestamps are `timestamp_ntz`** (no time zone). The source gives local wall-clock
  times with no zone, and bronze was sliced by the month written in that text. A plain
  `timestamp` is an instant shown in the session's time zone, so a session in another
  zone would move orders placed near midnight into another day or month.
  `timestamp_ntz` stores what the file says and cannot shift. Two tests cover this, and
  they prove different things:
  - *No conversion was applied in staging*: the month of `purchased_at` must equal the
    month in the name of the bronze file the order was landed in. This says nothing
    about the type; it would also pass with a plain `timestamp` read in a UTC session.
  - *The type is `timestamp_ntz`*: a test on `typeof()` of the four timestamp columns.
    This is the one that fails if someone changes the cast.
- **Money is `decimal(10, 2)`**, not `double`. Decimals add up exactly, so totals in
  silver match bronze to the cent (see the reconciliation below).
- **Casts to timestamps, dates and integers are strict.** A malformed value raises an
  error; it does not become a null. Staging models are views, so the error appears when
  a test or a downstream table reads the column, not when the view is created.
- **Casts to `decimal(10, 2)` are not strict about precision.** A value with more than
  two decimal places (`10.999`) is rounded silently, with no error. Every amount in
  the full dataset has exactly two decimals, and three tests on the bronze sources
  (`price`, `freight_value`, `payment_value`) now assert that format, so a value that
  would be rounded fails a test first.
- `_ingested_at` stays a normal UTC `timestamp`: it is a real instant, set by the loader.

### Text

Three macros in [macros/clean_text.sql](../macros/clean_text.sql) keep the rules identical
everywhere:

- `clean_text`: trim, collapse repeated whitespace, lower-case, empty to null.
- `strip_accents`: `são paulo` becomes `sao paulo`, so spellings can be matched.
- `trim_whitespace`: for free text (review comments). Removes whitespace at both ends,
  line breaks included, which SQL `trim()` would leave; keeps case and content.

The first two are applied to city names and category names. State codes are trimmed
and upper-cased. Ids and zip prefixes are left exactly as they are: they were checked to
be clean, and a zip
prefix must stay text so that `01037` keeps its zero (tested with a five-digit pattern).

Staging normalises **form, not meaning**. A seller who typed `sao paulo / sao paulo`, an
e-mail address or a zip code in the city field keeps that value (a handful of sellers).
Nothing is translated in staging; the English category arrives in
`int_products__with_category`.

### Deduplication: only sellers and products

Removing rows is done only where the raw data really holds more than one row for the
same thing:

| Table | Duplicates in bronze? | What staging does |
|-------|-----------------------|-------------------|
| `sellers`, `products` | Yes, by design: a change batch appends a new version of an id | Keeps the **current** version: latest `_ingested_at` per id, file name as tie-break |
| `geolocation` | Yes: 261,831 rows repeat another row exactly | **Keeps them.** A repeat is one more observation of a point and gives it weight when the prefix is collapsed |
| `order_reviews` | No: `(review_id, order_id)` is unique | Keeps all; choosing one review per order is a business rule, done in intermediate |
| `order_payments`, `order_items`, `orders`, `customers` | No | Keeps all |

**Sellers and products: where the history is.** Bronze is append-only, so after a change
batch an id has several rows there. `stg_olist__sellers` and `stg_olist__products` expose
one row per id, the version that arrived last. Since Phase 5a every version is exposed
too, cleaned by the same rules, in `stg_olist__seller_versions` and
`stg_olist__product_versions` (one row per bronze row); the current-version models
select from them. `int_sellers__versioned` and `int_products__versioned` then give each
version the dates it was valid between, which is what the type 2 dimensions in gold are
built on ([GOLD.md](GOLD.md#history-type-2-dimensions)). The current-version models are
what the dbt snapshots read: a snapshot compares "the current
row per id now" with "the current row per id at my last run", so it must read a model
with one row per id. Both models carry `_ingested_at` (it changes when a new version
arrives, so it works as an "updated at" column) and `_source_file` (it tells a change
batch from the first load).

Today: 3,115 seller rows in bronze become 3,095 sellers, 20 of them on their batch-1
version; 32,981 product rows become 32,951 products, 30 of them on their batch-1 version.

`unique` on the id proves there is one row per seller, not that it is the newest one: a
flipped sort would keep the oldest version and still pass. The generic test
[is_latest_version_of](../tests/generic/is_latest_version_of.sql) closes that gap by
comparing each kept row's `_ingested_at` with the newest one in bronze.

### One review per order: the latest answer

547 orders in the full dataset have two or three reviews, and for 202 of them the scores
differ. `int_order_reviews__latest_per_order` keeps the review with the latest
`review_answered_at`: the customer's final word. Averaging was rejected because it
invents scores nobody gave and cannot carry a comment. No two reviews of an order share
an answer time in the full dataset; the extra sort keys (`review_sent_date`, `review_id`)
exist only to keep the result deterministic if that ever changes. `review_count` says
how many reviews the order had.

`review_id` still repeats in that model (one review attached to several orders), so
count reviews in staging, never by counting its rows.

### Payments to order grain

`int_order_payments__aggregated_to_orders` sums payments per order: total, count, one
value column per payment type, the highest instalment count, and
`primary_payment_type`.

`primary_payment_type` is **the type that paid the largest share of the order**:
payments are summed per type, and the type with the highest total wins. Two vouchers of
30 and a card of 40 give `voucher`. The alternative, the type of the single largest
payment, would answer `credit_card` there; it depends on how a payment happened to be
split, and the two readings differ on 40 orders in the full dataset. If two types paid
exactly the same amount, the one used first wins (no such tie exists in the data). A
test checks the result a second way: the value column of the chosen type must equal the
largest of the five.

2,246 orders mix two payment types, so the label is for grouping and the per-type
columns are the full picture.

### One row per zip prefix

`int_geolocation__collapsed_to_zip_prefix` turns a million points into a lookup:

- **Position: the median** latitude and longitude. Some points are plainly wrong (a
  Brazilian zip located in Portugal); a median ignores them, an average does not.
- **Points outside Brazil are ignored** (latitude -34.0 to 5.5, longitude -74.1 to
  -28.6, which includes Fernando de Noronha). 31 points fall outside. Four prefixes have
  no point inside and keep their row with a **null position**.
- **City and state: the most frequent pair** among the prefix's points, chosen together
  so they match; ties go to the alphabetically first.

A median needs a majority to outvote a wrong point, and some prefixes do not have one:
1,042 prefixes have a single point and 641 have two. With two points the median is
simply the midpoint, so where the two are far apart the position is a place between
them that is neither. That is the case for **32 prefixes** (two points or fewer, more
than one degree apart, roughly 100 km). The position is good for a map of Brazil, not
for measuring distances for those prefixes; `point_count` shows how much evidence a
row rests on.

### Delivery measures

`int_orders__delivery_metrics` has every order, and two flags that mean different
things:

| Flag | True when | Use it to |
|------|-----------|-----------|
| `is_delivered` | `order_status = 'delivered'` | Count delivered orders |
| `has_delivery_measures` | delivered **and** a customer delivery date exists | Know which orders the measures cover |

The measures (`days_to_deliver`, `delivery_delay_days`, `is_late`) are filled exactly
when `has_delivery_measures` is true and are null otherwise:

- 8 orders in the full dataset are `delivered` with no delivery date. They count as
  delivered, but nothing can be measured, so the two flags differ for them.
- 6 orders are `canceled` but have a delivery date: a canceled order is not a delivery,
  so both flags are false.
- There is no "overdue" flag for orders still in transit; it would need a "today".

So a late rate is `count_if(is_late) / count_if(has_delivery_measures)`, not divided by
delivered orders, and `avg(days_to_deliver)` needs no filter because averages skip
nulls.

**Late is judged on dates.** The promise is a day, so an order that arrives at 15:00 on
the promised day is on time. In the full dataset 6,534 measured orders are late by
date; comparing timestamps instead would call 7,826 late. `delivery_delay_days` is
positive when late, zero on the promised day, negative when early.

`delivered_to_carrier_at` is not used in any measure: it is earlier than the purchase on
166 orders and later than the customer delivery on 23.

### One row per person

`int_customers__unique_customers` is keyed on `customer_unique_id`. It starts from
**orders**, because the customers table is loaded in full and also holds people whose
orders have not landed. The address is the one on the person's **most recent order**:
250 people used more than one zip prefix (39 more than one state).

### Product category

`int_products__with_category` left-joins the translation. `product_category` is never
null: the English name, else the Portuguese name (2 categories have no translation), else
`unknown` (610 products have no category). `has_category_translation` tells them apart.

## Materializations

Set per folder in [dbt_project.yml](../dbt_project.yml), where the trade-off is spelled
out.

| Layer | Materialization | Why |
|-------|-----------------|-----|
| staging | view | Light casts; always reflects bronze; nothing to store or refresh |
| intermediate | view | Light logic. A view is recomputed by every test and every model that reads it, which is affordable here; dashboards read the marts (tables), never these views |
| `int_geolocation__collapsed_to_zip_prefix` | **table** | A median over a million static rows; as a view it would be recomputed by every query and test |

## Tests

`dbt build --select staging intermediate` runs 265 tests (counted with `dbt ls` after
Phase 5a, which added the four version models; they and the seed `change_batches` that
dates the versions are described in [GOLD.md](GOLD.md#history-type-2-dimensions)):

- **178 on the 20 silver models** (105 on staging, 73 on intermediate);
- **19 defined elsewhere that read a silver model**, so the selector includes them: 14
  from the marts file, 2 on the snapshots and 3 singular tests. They need gold and the
  snapshots to exist;
- **68 on the bronze sources**. They are selected too because the sources file lives in
  `models/staging/`, and a path selector picks up everything defined under that path.
  65 date from Phase 2; 3 were added here (amounts have exactly two decimals).

Each model's first tests state its grain (`unique` and
`not_null` on the key). The four traps in the plan, and where each is tested:

| Trap | Test |
|------|------|
| `customer_id` is per order, not per person | `unique` on `int_customers__unique_customers.customer_unique_id`; `sum_matches`: the people's order counts add up to the number of orders |
| `review_id` is not unique; several reviews per order | `(review_id, order_id)` unique in staging; `order_id` unique in `int_order_reviews__latest_per_order`; `sum_matches` on `review_count` |
| Several payments per order (fan-out) | `(order_id, payment_sequence)` unique in staging; `order_id` unique in the aggregate; `sum_matches`: the aggregate's total equals the staging total |
| Many geolocation rows per prefix | `unique` on the prefix in the collapsed model; `sum_matches` on `point_count` |

`sum_matches` is this project's own generic test
([tests/generic/sum_matches.sql](../tests/generic/sum_matches.sql)). A unique key proves
an aggregate has the right grain; it does not prove the amounts survived. This compares
a total in the aggregate with the same total in its parent.

Tests are kept only if they could fail. A test that merely restates the SQL it checks
(latitude inside the box the model filters on, `is_late` agreeing with the delay it is
computed from) is always green and proves nothing, so there are none.

**Tests that are deliberately absent**, because the data breaks them: "a delivered order
has a delivery date" (8 exceptions), "the carrier date is after the purchase" (166),
"every order has a payment, a review or an item", "payments are above zero" (9 are 0),
"items plus freight equals payments" (303 orders differ), and "every zip prefix exists in
geolocation".

All tests were checked against the full CSVs on the owner's machine, held-back months
included, so landing 2018-06 to 2018-10 should not break one. That check was local; the
held-back months have not been landed on the warehouse.

## Reconciliation with bronze

After the first load (months through 2018-05, change batch 1), 3 December 2026:

| Measure | Bronze | Staging | Intermediate |
|---------|-------:|--------:|-------------:|
| Orders | 80,450 | 80,450 | 80,450 |
| Item rows | 91,231 | 91,231 | 91,231 (sum of `item_count`) |
| Item price, BRL | 10,976,180.84 | 10,976,180.84 | 10,976,180.84 |
| Freight, BRL | 1,782,492.33 | 1,782,492.33 | 1,782,492.33 |
| Payment rows | 84,242 | 84,242 | 84,242 (sum of `payment_count`) |
| Payment value, BRL | 12,890,996.34 | 12,890,996.34 | 12,890,996.34 |
| Orders with a payment | 80,449 | 80,449 | 80,449 rows |
| Review rows | 80,302 | 80,302 | 80,302 (sum of `review_count`) |
| Orders with a review | 79,781 | 79,781 | 79,781 rows |
| Orders with an item | 79,780 | 79,780 | 79,780 rows |
| Sellers (rows / ids) | 3,115 / 3,095 | 3,095 / 3,095 | |
| Products (rows / ids) | 32,981 / 32,951 | 32,951 / 32,951 | 32,951 |
| Geolocation points | 1,000,163 | 1,000,163 | 1,000,163 (sum of `point_count`) |
| Zip prefixes | 19,015 | 19,015 | 19,015 rows |
| People with a landed order | 77,808 | | 77,808 rows |

Of the 80,450 orders, 77,869 are `delivered` (`is_delivered`), 77,867 have measures
(`has_delivery_measures`), and 5,862 were late.

## What gold needs to know

1. **Fact grain.** `fct_order_items` reads `stg_olist__order_items`. Order-level values
   (payments, review, delivery) join on `order_id` from the `int_` models, all of which
   are unique on `order_id`, so the fact cannot fan out.
2. **Do not sum order-level values at item grain.** Once `total_payment_value` sits on
   every item row of an order, summing it counts it once per item. Keep order-level
   measures on `obt_orders`, or allocate them to items deliberately.
3. **Left joins** to payments, reviews, item totals and geolocation (see the table above).
4. **`dim_customer`** comes from `int_customers__unique_customers`. The fact reaches it
   through `stg_olist__customers` (`customer_id` to `customer_unique_id`).
5. **`dim_product`** comes from `int_products__with_category`; group by
   `product_category`.
6. **`dim_seller`** comes from `stg_olist__sellers`. `seller_city` is free text; the
   geolocation lookup by `seller_zip_code_prefix` gives a cleaner city, when it exists.
   - **Join on zip prefix, never on city name.** City strings do not match across
     models: for sellers and customers found in the lookup, the city differs from the
     lookup's for 105 sellers and 181 customer records (spelling variants, districts,
     junk).
   - **`seller_state` is as given in the source, not corrected.** For 35 sellers it
     disagrees with the state of their zip prefix in the lookup (none of them from a
     change batch). Decide in gold which one a "sales by state" chart uses, and say so.
     Customer states agree with the lookup everywhere.
   - **Positions of sparse prefixes are rough**: see "One row per zip prefix" (32
     prefixes sit between two distant points; 4 have no position).
7. **`dim_date`**: `cast(purchased_at as date)` is the order date. Do not convert time
   zones. Dates in the data run from 2016-09-04 to 2018-10-17 for purchases; deliveries
   and estimates run later.
8. **Sellers and products show their current attributes**, so every sale, old or new,
   is reported under the seller's current city and the product's current category.
   **The Phase 5 snapshot will not fix this by itself. Open design point:**
   - A dbt snapshot stamps a version with the time the snapshot *ran*
     (`dbt_valid_from`). That will be a 2026 load time. The sales are from 2016 to
     2018, so joining a sale to "the version valid on the sale date" finds nothing
     useful: every sale predates every version.
   - Change batch 1 landed before any snapshot exists, so the first snapshot sees those
     20 sellers and 30 products already changed. Their pre-change values will never be
     in a dbt snapshot. They exist only in bronze.
   - Options for Phase 5 (not implemented here): build the SCD2 validity ranges from
     the bronze history instead of from a snapshot; or give each change batch a
     simulated business-effective date inside the sales period and use that as the
     validity date.
   - **Resolved in Phase 5a, with both:** the versions are derived from bronze, and a
     seed gives each change batch an effective date. Gold now reports each sale with
     the attributes valid on its purchase date. See
     [GOLD.md](GOLD.md#history-type-2-dimensions).
9. **For the incremental fact (Phase 5).** Every staging model carries `_ingested_at`,
   and the order-grain aggregates carry the latest `_ingested_at` of their rows. The
   four order tables are loaded by separate statements with different times, so the
   "new since my last run" filter has to be applied per table. **Done in Phase 5b**:
   see [INCREMENTAL.md](INCREMENTAL.md). The delivery rules of
   `int_orders__delivery_metrics` also gained a unit test there
   ([_int__unit_tests.yml](../models/intermediate/_int__unit_tests.yml)).
10. **Payments are not item revenue.** `total_order_value` (items plus freight) differs
    from `total_payment_value` on 303 orders. Choose one as "revenue" and say which.
