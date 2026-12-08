# Incremental loading: the fact table that is not rebuilt

Every model in this project is rebuilt from scratch on each run, except one.
`fct_order_items` is **incremental**: after its first build, each run works out which
orders have something new, recomputes only those, and merges them into the table.

This page explains what that means in dbt, the design chosen here and why, the proof
that it is correct, and what to do when it is not enough. It also covers the two kinds
of test (unit and data), source freshness now that data lands again, and the docs site.

## Run it

Since Phase 6 a scheduled Databricks job lands each month and builds `prod`
([AUTOMATION.md](AUTOMATION.md)); 2018-07 was landed that way. By hand, on `dev`, the
same two steps are: land a month, then build.

```powershell
. .\scripts\load-env.ps1
```

```powershell
python ingestion\load_bronze.py --from 2018-08 --through 2018-08 --skip-dimensions
```

```powershell
dbt build
```

Landing from the PC takes that month away from the job, which will find it in bronze
and move on to the next; see [BRONZE.md](BRONZE.md#run-it).

Other commands this page refers to:

| Command | What it does |
|---------|--------------|
| `dbt build` | Seeds, snapshots, models and tests in DAG order. The fact runs incrementally if its table exists |
| `dbt build --full-refresh --select fct_order_items+` | Rebuilds the fact from all of bronze, then runs everything downstream of it |
| `dbt test --select "test_type:unit"` | Only the unit tests |
| `.\scripts\verify-incremental.ps1` | Proves the incremental fact equals a rebuild from scratch (one to two minutes) |
| `dbt source freshness` | How long since each order table last received data |
| `dbt docs generate` | Builds the documentation site into `target/` |

## What "incremental" means in dbt

A dbt model is a `select`. The **materialization** decides what dbt does with it:

| Materialization | What dbt runs | Used here for |
|-----------------|---------------|---------------|
| `view` | `create view as <select>` | Staging and intermediate |
| `table` | `create or replace table as <select>`: everything, every run | Dimensions, `obt_orders` |
| `incremental` | First run: the same as `table`. Later runs: `<select>` returns only the rows to add or change, and dbt writes them into the existing table | `fct_order_items` |

The same SQL file serves both runs. The difference is made by one Jinja function:

```sql
{% if is_incremental() %}
    where order_id in (select order_id from changed_orders)
{% endif %}
```

`is_incremental()` is true when three things hold: the model is configured as
incremental, its table already exists, and the run is not a `--full-refresh`. When it is
false the block is simply absent from the SQL and the model selects everything. Open
`target/compiled/olist/models/marts/fct_order_items.sql` after a run to see the query
that was really sent.

`{{ this }}` is the other piece: it is the model's own table, as it stands before the
run. The incremental branch reads it to find out how far it got last time.

### Merge or append

How the returned rows are written is the **incremental strategy**:

| Strategy | SQL | Fits |
|----------|-----|------|
| `append` | `insert into` | Rows that never change once written, such as an event log. A row sent twice is stored twice |
| `merge` | `merge into ... on <unique_key>`: a returned row whose key is already in the table **replaces** it, a new key is inserted | Rows that can change after they are first written |

The fact uses `merge` on `order_item_key`, because its rows do change: a payment that
lands after its order's items changes the amount allocated to rows that are already
stored (shown below). With `append` those rows would be stored a second time. Merge
also makes a repeated run harmless: recomputing an order that has not changed replaces
its rows with identical ones.

Merge never deletes. A row that is in the table and not in the returned set stays as it
is. Whether that is safe depends on the source; see
[Can a row disappear](#can-a-row-disappear).

## The design

All of it is in the first forty lines of SQL in
[models/marts/fct_order_items.sql](../models/marts/fct_order_items.sql).

### What counts as new: one high-water mark per source

A fact row is computed from three bronze tables: `order_items` (the row itself),
`orders` (purchase date, status, customer) and `order_payments` (the allocated payment).
The loader loads each table with its own `COPY INTO`, and each statement stamps its rows
with its own `_ingested_at` ([BRONZE.md](BRONZE.md#why-slices)). So "what arrived since
my last run" has to be asked three times, each table against its own mark.

The fact stores the three load times on every row (`_orders_ingested_at`,
`_items_ingested_at`, `_payments_ingested_at`). The maximum of each column is that
source's **high-water mark**: the newest load that has reached the table.

```sql
loaded_through as (
    select
        coalesce(max(_orders_ingested_at),   timestamp '1900-01-01') as orders_ingested_at,
        coalesce(max(_items_ingested_at),    timestamp '1900-01-01') as items_ingested_at,
        coalesce(max(_payments_ingested_at), timestamp '1900-01-01') as payments_ingested_at
    from {{ this }}
),

changed_orders as (
    select order_id from orders   where _ingested_at > (orders mark)
    union distinct
    select order_id from items    where _ingested_at > (items mark)
    union distinct
    select order_id from payments where _ingested_at > (payments mark)
    union distinct
    select order_id from this_table where '-1' in (customer_key, product_key, seller_key)
)
```

The fourth list has nothing to do with load times: it brings back orders stored on the
unknown member, so that they are looked up again
([below](#when-a-full-refresh-is-needed)). It returns nothing today.

Three ways to choose a mark were considered:

| Where the mark comes from | Why not, or why |
|---------------------------|-----------------|
| The clock: "rows loaded in the last N hours" | Wrong as soon as a run is skipped or late. Rows older than N hours are never picked up |
| One mark, `max(_ingested_at)` of the table, applied to all three sources | Correct only while loads of different tables never overlap. `_ingested_at` is when a `COPY INTO` *started*; its rows become visible when it *commits*. Suppose a payments load starts at 10:00:00 and commits at 10:00:40, an items load runs from 10:00:20 to 10:00:25, and dbt runs at 10:00:30. The mark becomes 10:00:20. The payments surface afterwards carrying 10:00:00, older than the mark, and are skipped for good |
| **One mark per source, read from the table itself** (chosen) | Each source is only ever compared with itself, so the tables may be loaded in any order, at any distance, even at the same time. A mark moves only when rows of that source really arrive in the table. A failed run merges nothing, so the marks stay where they were and the next run picks the same rows up. The worst a stale mark can do is repeat work; it cannot skip any |

A **lookback** (subtract an hour from the mark, to be safe) was left out on purpose. It
is the usual remedy when the timestamp is written by the source application and rows
can arrive with an old timestamp. Here `_ingested_at` is written by the warehouse, one
value per `COPY INTO`, and a table's loads run one after another, so within one table
no row can appear later carrying an earlier time. That is the one assumption: two loads
of the **same** bronze table never run at the same moment.

It holds as long as **one loader process runs at a time**: a process loads a table's
files one statement after another. Nothing enforces it. There is no lock, and two
loader processes started together could each run a `COPY INTO` on the same table. The
one that started first and committed last would surface rows carrying a time older
than a mark the fact already holds, and those rows would be skipped with no test
noticing until `scripts/verify-incremental.ps1` is run. A scheduler must therefore
never start a load while another is running (Phase 6: one job, no concurrent runs).

Two details in the SQL:

- **`coalesce`.** `max()` of an empty or all-null column is null, and `x > null` is
  never true, so without it the query would select nothing, silently.
- **`>` and not `>=`.** All rows of one `COPY INTO` share one `_ingested_at` and become
  visible together, so the rows carrying the mark's own time are already in the table.

**Reviews are not a trigger.** The task for this phase listed four tables, reviews
among them. The fact has no column that comes from a review, so a new review cannot
change any of its rows; recomputing on it would be work for an identical result, and
would need a fourth watermark column in the contract. Reviews matter to `obt_orders`,
which is rebuilt in full.

**A corner that costs nothing.** The orders mark is the newest order load *among orders
that have items*, because only those have fact rows. If the most recent orders load
contained no order with an item, its orders would be selected again on every run, and
return no rows each time. It will happen once: in the CSVs the 4 orders of 2018-10 have
no items at all (and the 16 of 2018-09 have one item between them). If 2018-10 is
landed in a run of its own, those 4 orders are looked at again on every later run. The
cost is a handful of rows, and the result is still correct.

### Why whole orders are recomputed

The payment of an order is split across its items, with window functions over all the
items of the order ([GOLD.md](GOLD.md#the-allocation-rule)). An item's amount therefore
depends on its siblings and on the order's payment. If only the new rows were computed:

- a payment arriving after the items would have nothing to attach to: the item rows are
  not new, so they would keep a null allocation for ever;
- an item arriving after its siblings would be allocated as if it were the only item.

So the unit of work is the order. `changed_orders` lists every order with a new row in
any source, and the query then reads **all** items of those orders, old and new:

```sql
items as (
    select * from stg_olist__order_items
    where order_id in (select order_id from changed_orders)
)
```

This is the only place the filter is applied. Everything else in the model starts from
those items and reaches orders, payments and dimensions through joins on their keys, so
restricting the items restricts the whole query.

### Late-arriving data

"Late" has two meanings, and the model treats them differently.

**A row that lands later than the rest of its order** (the payments file a day after
the orders file). Handled, with no special case: the late row is newer than its
source's mark, its order is recomputed, and the merge updates the rows that were there.
This was tested for real; see the proof below.

**A change to a dimension that reaches back in time** (a seller's new address dated
before sales that are already stored). Not handled by any watermark: no order row is
new, so nothing is recomputed, and the stored rows keep the key of the version that
used to be valid. The project avoids it by rule (a change batch takes effect after the
latest landed month, [GOLD.md](GOLD.md#effective-dating)) and detects a breach with
`fct_order_items__keys_are_valid_on_purchase_date`. The remedy is a full refresh.

### Can a row disappear

Merge never deletes, so the design is only correct if a fact row never has to go away.
Here it cannot:

- Bronze is append-only. No order, item or payment is ever removed or edited.
- The staging models of the four order tables pass every bronze row through. (Sellers
  and products are deduplicated to their latest version, but they do not produce fact
  rows.)

An order can therefore gain rows and never lose one. The one exception is manual: the
"Redoing a table" procedure in [BRONZE.md](BRONZE.md#redoing-a-table) drops and reloads
a bronze table. After it, run a full refresh.

### Why the dimensions and `obt_orders` are not incremental

| Model | Rows | Full rebuild | Why it stays a table |
|-------|-----:|-------------:|----------------------|
| `dim_customer` | 84k | 9 s | `order_count` and the latest address depend on **all** of a person's orders; a new order changes an old customer's row |
| `dim_seller`, `dim_product` | 3k, 33k | 11 s | Small, and a new version changes the previous version's `valid_to` |
| `dim_date` | 1.8k | 7 s | Generated, not loaded |
| `obt_orders` | 87k | 12 s | See below |

`obt_orders` could be made incremental the same way (it carries four watermarks, one
more than the fact, because reviews do feed it). It was left a table, for three reasons.
At this size the saving would be a few seconds per run. Its city and state columns come
from the geolocation lookup and its customer key from `dim_customer`, so there are more
ways for a stored row to go stale than in the fact. And a table that is rebuilt from
scratch cannot drift: it serves as the reference the incremental fact is checked
against on every build ([the drift test](#the-guards-that-run-on-every-build)). One
incremental model with one proof is easier to trust than two.

## Schema changes, contracts and `--full-refresh`

Checked on dbt-core 1.12.7 with dbt-databricks 1.13.1, on a throwaway incremental model
with an enforced contract, a primary key and a `not_null` column.

| Question | What happens |
|----------|--------------|
| Contract enforced, `on_schema_change` not set (default `ignore`) | The project does not parse: "Models materialized as incremental with contracts enabled must set on_schema_change to 'append_new_columns' or 'fail'". `sync_all_columns` is refused too |
| A column is added to the model, `on_schema_change: fail` | The run stops before writing: "The source and target schemas on this incremental model are out of sync", listing the column |
| A column is added, `on_schema_change: append_new_columns` | The column is added to the table. Rows written before have **null** in it; only rows of this run are filled |
| A column's type changes in the SQL, `fail` | Stopped the same way ("New column types: amount bigint"). Nothing is written |
| A column is removed from the model (SQL and YAML), `fail` | Stopped the same way ("Target columns not in source: note (string)"). The table keeps the column and gets no new version |
| A null arrives in a `not_null` column on an incremental run | The merge fails with `DELTA_NOT_NULL_CONSTRAINT_VIOLATED`. The table is untouched: same rows, same constraints, no new version in its history |
| Constraints after incremental runs | Unchanged. The table is not re-created, so the primary key, foreign keys and `not_null` set by the first build stay |
| `--full-refresh` | `create or replace table ... as select`, then the constraints are applied again. Delta history is kept (the table's earlier versions can still be queried). Same sequence as a `table` model |

**The fact uses `fail`.** With `append_new_columns` a new column would hold values for
orders processed from now on and null for every earlier one. The table would no longer
equal a full rebuild, which is the property everything else here relies on. `fail` makes
a column change a deliberate act: change the SQL and the YAML, then run
`dbt build --full-refresh --select fct_order_items+`.

One consequence is better than on a `table` model. [GOLD.md](GOLD.md#materialization-and-contracts)
describes how a full build enforces `not_null` only after the table has been replaced,
so a null gets in and the build fails afterwards. On an incremental run the constraint
already exists on the table and Delta checks it inside the merge: the bad batch is
rejected whole. A `--full-refresh` behaves like the `table` case again.

## When a full refresh is needed

```powershell
dbt build --full-refresh --select fct_order_items+
```

| Situation | How you find out |
|-----------|------------------|
| A column of the fact was added, removed, renamed or retyped | The run fails with "schemas are out of sync" |
| The allocation or any other logic in the model changed | Nothing fails: old rows keep the old logic. Run it when you change the SQL; `scripts/verify-incremental.ps1` shows the difference |
| A change batch was dated on or before sales already in the fact (back-dated) | `fct_order_items__keys_are_valid_on_purchase_date` fails |
| An effective date in `seeds/change_batches.csv` was edited after fact rows exist | The `relationships` tests on `seller_key` / `product_key` fail (stored keys no longer exist) |
| A bronze table was dropped and reloaded | `fct_order_items__agrees_with_obt_orders`, or the row-count and total tests |
| A sale was stored on an outdated seller or product version, because the fact was built before its dimensions had the new version | `fct_order_items__keys_are_valid_on_purchase_date` fails |
| The model is deployed to a target where the table already exists as a plain table | Nothing fails, but do it once so the table is created by the incremental materialization |

`--full-refresh` applies to every incremental model and every seed selected, so select
the fact explicitly. It does **not** rebuild snapshots: nothing does, by design.

**Always build the fact together with what it reads.** `dbt build`, or
`--select +fct_order_items`. The dimensions are tables and the fact reads whatever they
hold when it runs, so they must have seen the new data first. Built alone, the fact can
store two kinds of wrong key, and they are not equally serious:

- **The unknown member's key (`'-1'`)**, for a customer, product or seller the
  dimension does not have yet. This one **repairs itself**: besides the three load-time
  lists, `changed_orders` has a fourth branch that re-selects every order holding `'-1'`
  in any key, so the next run looks the dimensions up again. Without it the row would
  keep `'-1'` for good, because no bronze row of that order is new. Until the next run
  `fct_order_items_has_no_unknown_members` warns. An order whose customer, product or
  seller is really missing is recomputed on every run and stays on `'-1'`, which is also
  what a rebuild stores. The branch costs one read of three columns of the fact per run
  and returns nothing today.
- **A real but outdated version key**, for a sale made after a seller moved or a
  product was re-categorised, when the dimension does not have the new version yet. The
  row looks complete, nothing re-selects it, and only
  `fct_order_items__keys_are_valid_on_purchase_date` notices. The cure is a full
  refresh.

Building with parents does not close every door on the first kind. The fact reads
bronze through views and the dimensions as tables, so **a load that commits while a
build is running**, after `dim_customer` was built and before the fact runs, shows the
fact orders whose customer the dimension has not seen. Only `customer_key` is exposed
(`dim_customer` is derived from the landed orders; sellers and products are loaded in
full). The fourth branch repairs those rows on the next build as well. Even so, do not
load during a build: until that next build the drift test against `obt_orders` can
fail and the unknown-member test warns.

The repair is covered by a unit test
(`incremental_run_revisits_rows_on_the_unknown_member`), not by the staged landing: no
row has ever been on the unknown member in `dev`.

## The proof

An incremental model is correct if, at any moment, its table is the table a rebuild
from scratch would give. That was tested by landing a month in pieces and comparing
after every step.

### The comparison

[scripts/verify-incremental.ps1](../scripts/verify-incremental.ps1) builds the fact and
everything upstream of it into throwaway schemas (`verify_silver`, `verify_gold`) with
the `ci` target and `--full-refresh`. The fact there is a full build by definition, and
it reads the same bronze. Then
[macros/assert_same_rows.sql](../macros/assert_same_rows.sql) compares it with
`dev_gold.fct_order_items`:

- the row counts;
- a **checksum per row**: all 23 columns packed into JSON and hashed with `sha2`, so
  that a difference in any column of any row shows, nulls included;
- a full outer join on `order_item_key`, sorting every key into "same", "different",
  "only in the incremental table" or "only in the rebuild".

It drops the throwaway schemas and then exits with code 1 unless every row is "same"
(the script catches a failure, cleans up, and ends with an explicit `exit`, so the code
is the same whether it is typed at a prompt or called by another script). The macro
also refuses two tables whose columns differ, and two empty tables. The script refuses
a schema prefix that does not start with `verify`: with `-Prefix dev` the "throwaway"
build would replace the dev fact and compare it with itself.

It does not touch the table under test, which matters: a check that ran
`--full-refresh` on dev would replace the incremental table with a fresh one, and every
later step would start from a rebuild instead of from accumulated runs.

### What was done (4 December 2026, `dev` target)

2018-06 was landed in three steps with the loader's `--only` option, the way a feed
arrives when it misbehaves, with a dbt run after each:

| Step | Bronze after the step | Incremental run | Fact rows | Equal to a rebuild |
|------|----------------------|-----------------|----------:|:------------------:|
| 0. Switch to incremental (`--full-refresh`), then a second run | Through 2018-05 | Merge: 0 inserted, 0 updated | 91,231 | Yes |
| 1. `--only orders` | + 6,167 orders, no items | 0 inserted, 0 updated: an order without items has no fact row | 91,231 | Yes |
| 2. `--only order_items` | + 7,078 items, no payments yet | 7,078 inserted, all with a null `allocated_payment_value` | 98,309 | Yes |
| 3. `--only order_payments order_reviews` | + 6,419 payments, 6,147 reviews | **0 inserted, 7,078 updated**: the rows of step 2 received their allocation | 98,309 | Yes |
| 4. Change batch 2, effective 2018-07-01 | + 20 seller and 30 product versions | 0 inserted, 0 updated | 98,309 | Yes |

"Equal to a rebuild" in this table means: equal to the fact built from scratch in the
empty verify schemas. The dev table itself was last created at step 0 (version 133 in
its Delta history, `describe history`). It was not the only time the table was created
that day: versions 0 to 133 hold 14 `create or replace`, the builds made before the
proof began, while the model was still a plain table and while it was being converted.
One of them (version 67) wrote 91,842 rows, a count no state described here has, and
was replaced a minute later. From version 133 on the history holds only merges, so
every step of the proof ran against a table that had only been added to. The script's
output was
the same at steps 2 to 4, and again after the last build of the phase:

```text
a = dev_gold.fct_order_items, b = verify_gold.fct_order_items, key = order_item_key, 23 columns
rows in a .............. 98309
rows in b .............. 98309
same key, same checksum  98309
same key, different .... 0
only in a .............. 0
only in b .............. 0
EQUAL: the two tables hold the same 98309 rows.
```

Step 3 is the one the design exists for. Had the model only processed new item rows,
nothing would have happened at step 3 and 7,078 rows would have stayed unpaid.

**The check can fail.** Between landing and running dbt the script was run on purpose,
twice, and reported a difference both times (exit code 1). The comparison macro was
also pointed at the table as it stood after step 2 (through Delta time travel) against
the table after step 3:

```text
same key, same checksum  91231
same key, different .... 7078
```

Totals after step 4: 98,309 rows, item prices 11,841,305.15, freight 1,940,045.13,
allocated payments 13,784,057.99, three rows with no allocation (the one order in the
dataset with no payment), no row on an unknown member. `dbt build` passed all 401
nodes at step 3 and again at step 4. The final build of the phase, with the two
singular tests added afterwards, ran 404 nodes: 26 models, 1 seed, 2 snapshots, 367
data tests and 7 unit tests passed (403), and the exposure is the one node with nothing
to run. The fact merged 0 rows in it, as it should with nothing new.

**After the review of the pull request** the filter gained its fourth branch (rows on
the unknown member) and two unit tests were added. The build was run again on the same
data: 406 nodes, 405 passed (367 data tests, 9 unit tests), the fact merged 0 rows
(version 151 of the table), and the verify script reported the same 98,309 equal rows.
The script's own guards were exercised too: `-Prefix dev` and four other bad argument
sets are refused before anything runs, a comparison that fails (pointed at a schema
with no fact) ends in exit code 1 with the throwaway schemas dropped, and the macro
rejects tables with different columns, two empty tables and a missing table.

### What the landing did to the dimensions

Landing June made the versions created by change batch 1 (effective 2018-06-01)
reachable for the first time, and the figures match what
[GOLD.md](GOLD.md#history-demonstrated) predicted from the CSVs:

| | On the version valid before 2018-06-01 | On the version valid from 2018-06-01 |
|---|---:|---:|
| Items of the 20 moved sellers | 571 (108,245.03 BRL) | 37 (7,673.57 BRL) |
| Items of the 30 re-categorised products | 38 (4,365.96 BRL) | 5 (502.33 BRL) |

Two of the 37 seller items were bought on 2018-06-01 itself and sit on the new version:
the first real rows on a range boundary. No product item falls on that day, which is
why the product side of the boundary is pinned by a unit test.

**Batch 2** was applied after June had landed, so by the rule it takes effect on
2018-07-01 (`seeds/change_batches.csv`). The latest purchase in the fact is 2018-06-30,
so no stored row needed a new key: the merge touched nothing, and all 388 items of the
20 sellers and 109 items of the 30 products sold so far stay on the earlier version.
Counted in the source CSVs for the same ids (which also gives the 388 and 109), 59
seller items and 10 product items were bought from July on: those will be the first
rows on the batch-2 versions when the held-back months land.

**The snapshots saw a change for the first time.** They had run before batch 2 (inside
the build of step 3) and ran again after it. `snap_sellers` went from 3,095 rows to
3,115 and `snap_products` from 32,951 to 32,981: for each of the 20 sellers and 30
products, the old row was closed (`dbt_valid_to` set to the load time of the new one)
and a new open row added. The `snapshot_agrees_with_versions` tests passed on both, so
what the snapshots observed agrees with the history derived from bronze.

### Timings

On the 2X-Small warehouse, model run time as dbt reports it:

| Run of `fct_order_items` | Rows written | Time |
|--------------------------|-------------:|-----:|
| Full build (first run or `--full-refresh`) | 91,231 | 22.5 s |
| Full build into the empty verify schema | 98,309 | 21.2 s |
| Incremental, nothing new | 0 | 11.8 to 13.9 s (15.3 s in the one run measured after the fourth branch of the filter was added) |
| Incremental, a month of items | 7,078 inserted | 14.4 s |
| Incremental, a month of payments | 7,078 updated | 17.3 s |

A full `dbt build` (406 nodes) takes about three and a half minutes either way; most of
that is the 367 data tests, not the fact.

Read these honestly: at 100,000 rows the incremental run saves about eight seconds, and
most of what remains is fixed cost (reading the three marks, planning the views,
checking the schema). The technique earns its complexity when the table is hundreds of
times larger and a rebuild takes an hour. It is here to be learned, and proved, on a
table small enough to rebuild and compare in seconds.

## The guards that run on every build

The script above is the full proof and costs a second build. Three cheaper guards run in
every `dbt build`:

| Test | What it catches |
|------|-----------------|
| [fct_order_items__agrees_with_obt_orders](../tests/fct_order_items__agrees_with_obt_orders.sql) | The fact drifting from the fully rebuilt `obt_orders`, order by order: item count, order value, allocated payment, status, purchase time, customer. Run against the fact as it stood between steps 2 and 3, it returns 6,160 orders |
| `equal_rowcount` and `sum_matches` against staging | Missing or extra rows, totals that do not reconcile |
| [bronze__order_months_are_complete](../tests/bronze__order_months_are_complete.sql) (a warning) | A month whose orders file has landed without its items, payments or reviews file. Freshness and the relationship tests both pass in that state. Run against bronze as it stood after step 1 it names three missing files for 2018-06, after step 2 two |

## Unit tests and data tests

Until this phase every test was a **data test**: a query over the real tables that
returns the rows breaking a rule. Phase 5b adds **unit tests**.

| | Data test | Unit test |
|---|-----------|-----------|
| Reads | The real rows in the warehouse | A few rows written in the YAML file |
| Runs | After the model is built | Before the model is built; a failure skips the build |
| Answers | Is the data we have sane? | Does the logic do what I intend? |
| Can fail on | Only cases the data contains | Any case you can write down |
| Good for | Keys, relationships, totals, ranges, freshness | Rounding, boundaries, null handling, branches |
| Defined in | `data_tests:` under a model or column, or a `.sql` file in `tests/` | `unit_tests:` in a YAML file |

A unit test names a model, gives made-up rows for each model it reads (`given`), and
states the rows it must return (`expect`). Only the columns that matter are written;
dbt fills the others with null. The nine tests are in
[models/marts/_marts__unit_tests.yml](../models/marts/_marts__unit_tests.yml) and
[models/intermediate/_int__unit_tests.yml](../models/intermediate/_int__unit_tests.yml):

| Unit test | The case the data cannot protect |
|-----------|----------------------------------|
| `allocation_gives_the_rounding_remainder_to_one_item` | 100.00 over three equal items is 33.33, 33.34, 33.33 |
| `allocation_splits_evenly_when_items_are_worth_nothing` | No order has items all worth 0; the guard against dividing by zero is otherwise never run |
| `allocation_is_null_when_the_order_has_no_payment` | Null, not 0 |
| `seller_version_is_the_one_valid_on_the_purchase_date` | Three versions; a sale at 23:59:59 the day before a change, at midnight on the day, on the second change; an unknown seller |
| `product_version_is_the_one_valid_on_the_purchase_date` | The same on the product side, where no real sale falls on an effective date |
| `incremental_run_recomputes_every_order_with_a_new_row` | The incremental branch: a settled order is left alone; a late payment, a late item and a new order row each bring back the whole order, and each is the only new row of its order |
| `incremental_run_copes_with_a_source_that_never_reached_the_table` | A null high-water mark (no stored row has a payment yet): the payment that arrives must still be picked up |
| `incremental_run_revisits_rows_on_the_unknown_member` | A stored row with key `'-1'` is recomputed although nothing new arrived for it |
| `delivery_measures_follow_the_rules` | Early, on the promised day at 23:59, late, canceled with a delivery date, delivered without one, still in transit |

They were checked the hard way, by breaking the model on purpose and running them:

| Change made to the model | Tests that failed |
|--------------------------|-------------------|
| Product join changed to `>` and `<=` | `product_version_is_the_one_valid_on_the_purchase_date` |
| Orders branch of the filter disabled | `incremental_run_recomputes_...` (`order_only` missing) |
| Items branch disabled | `incremental_run_recomputes_...` (`late_item` missing) |
| Payments branch disabled | `incremental_run_recomputes_...` (`late_payment` missing) and the null-mark test |
| `coalesce` removed from the payments mark | `incremental_run_copes_with_a_source_that_never_reached_the_table` |
| Unknown-member branch disabled | `incremental_run_revisits_rows_on_the_unknown_member` |

In every case all the other tests passed. This matters most for the items branch: in
the staged landing it was never the only thing selecting an order (after step 1 merged
nothing, the orders mark had not moved, so at step 2 the orders branch selected the
June orders too). The unit test is the only place where it acts alone.

Three things learned about unit tests on this dbt version:

- **`is_incremental()` must be stated.** A unit test does not build the model, so each
  test sets `overrides: macros: is_incremental:` to `true` or `false`.
- **`this` can be mocked**, as `input: this`. With the usual dictionary rows dbt looks
  up the real table's columns, and fails if the table does not exist: "Not able to get
  columns for unit test ... because the relation doesn't exist". That is the situation
  in a fresh schema, where unit tests run before their model is first built. Writing
  the fixture as SQL (`format: sql`) with just the columns the query reads avoids the
  lookup, and the test passed with no table present.
- **`expect` for an incremental model is what the query returns**, the rows to be
  merged. It is not the table after the merge.

Unit tests run on the warehouse (five to seven seconds each): they need a connection,
and the models they read must exist, because dbt reads column types from them. In a
`dbt build` that holds, since parents are built first.

## Source freshness

`dbt source freshness` compares `now` with `max(_ingested_at)` of each order table.
The thresholds were set in Phase 2 and reviewed now that data lands again:

| | Before landing (4 Dec, 14:51 UTC) | After landing (4 Dec, 15:32 UTC) |
|---|---|---|
| `orders` newest load | 3 Dec 20:01, about 19 hours old | 4 Dec 15:07, 24 minutes old |
| `order_items` | 3 Dec 20:04 | 4 Dec 15:11 |
| `order_payments` | 3 Dec 20:05 | 4 Dec 15:16 |
| `order_reviews` | 3 Dec | 4 Dec 15:16 |
| Result | 4 of 4 PASS | 4 of 4 PASS |

Before:

```text
14:51:23  1 of 4 PASS freshness of bronze.order_items .................................... [PASS in 1.74s]
14:51:23  2 of 4 PASS freshness of bronze.order_payments ................................. [PASS in 1.76s]
14:51:23  3 of 4 PASS freshness of bronze.order_reviews .................................. [PASS in 1.77s]
14:51:23  4 of 4 PASS freshness of bronze.orders ......................................... [PASS in 1.82s]
```

After:

```text
15:32:01  1 of 4 PASS freshness of bronze.order_items .................................... [PASS in 1.66s]
15:32:01  2 of 4 PASS freshness of bronze.order_payments ................................. [PASS in 1.65s]
15:32:01  3 of 4 PASS freshness of bronze.order_reviews .................................. [PASS in 1.65s]
15:32:01  4 of 4 PASS freshness of bronze.orders ......................................... [PASS in 1.65s]
```

The command prints only the verdict. The ages are in `target/sources.json` after a run
(`max_loaded_at`, `max_loaded_at_time_ago_in_s`); after landing they were 1,467 seconds
for orders, 1,259 for items, 931 for payments and 926 for reviews. The "before" load
times in the table are the high-water marks read from the fact that morning; the exact
time of the reviews load was not recorded.

**Decision: unchanged.** Warn after 35 days, no error threshold, on the four order
tables only.

- *35 days* still matches "a month is meant to land about monthly". If Phase 6 schedules
  landings more often, lower it to a little more than the schedule's interval.
- *Warn only* still holds, for the reason given in [BRONZE.md](BRONZE.md#source-freshness):
  the dataset is finite, and once 2018-10 has landed every table goes quiet for good. A
  scheduled job must not turn red because there is nothing left to load.
- *What freshness cannot see* became clear during the staged landing. After step 1 the
  orders table had a load a few minutes old and the other three a load from the day
  before. Freshness was not run at that moment, but its answer is not in doubt: every
  table was far inside 35 days, so all four pass. Freshness measures each table alone.
  A month that is half landed is caught by `bronze__order_months_are_complete` instead.

## The docs site

```powershell
dbt docs generate
```

```powershell
dbt docs serve
```

`generate` writes three files into `target/`: `manifest.json` (the project: every
model, test, macro, description and compiled query), `catalog.json` (what the warehouse
says about the built tables: columns, types, row counts) and `index.html` (a static
page that reads the other two). `serve` starts a local web server on them. Nothing is
published anywhere.

What this phase added so the site is worth opening:

- an overview page and three shared descriptions as **doc blocks**
  ([models/docs.md](../models/docs.md)). A doc block is named Markdown that a YAML
  description pulls in with `{{ doc('name') }}`; the descriptions of `_ingested_at` and
  `_source_file` were typed out on twenty columns and are now written once each;
- descriptions for the 16 macros and generic tests
  ([macros/_macros.yml](../macros/_macros.yml)) and the 8 singular tests
  ([tests/_singular_tests.yml](../tests/_singular_tests.yml)), which had none;
- an **exposure** for the planned dashboard
  ([models/marts/_exposures.yml](../models/marts/_exposures.yml)), so the lineage graph
  ends at the thing the data is for.

Every model, source and column already had a description (26 models, 302 columns).

### What the generated files contain

Checked on the files generated on 4 December, because Phase 6 may publish them:

| Looked for | `manifest.json` | `catalog.json` | `index.html` |
|------------|:---------------:|:--------------:|:------------:|
| Workspace host name | No | No | No |
| SQL warehouse HTTP path or id | No | No | No |
| Workspace id, or any run of 15 or more digits | No | No | Two, both numeric constants in the page's JavaScript |
| Access token | No | No | No |
| Any e-mail address | No | No | No |
| Table owner | n/a | Field present, empty on all 38 tables | n/a |
| A path on the local disk | **One**: `root_path` of the seed, the project folder | No | No |

What they do contain, and would make public:

- the catalog name (`workspace`) and the schema names of the target they were generated
  on (`dev_silver`, `dev_gold`, `dev_snapshots`);
- every model's raw and compiled SQL, all descriptions, tests and macros (the whole
  dbt package set, 923 macros);
- per table: column names and types, row count and size in bytes;
- `user_id`, the random id dbt keeps in `~/.dbt/.user.yml` for anonymous usage
  statistics, a `project_id` (a hash of the project name) and an invocation id.

`target/run_results.json` is not part of the site and does hold local paths (project
and log folders); do not publish the whole `target/` folder. `target/` is git-ignored.

For Phase 6: generate the site in CI, on the `prod` target, so that the schema names
are the real ones and `root_path` is the runner's checkout folder, and publish only
`index.html`, `manifest.json` and `catalog.json`. Setting
`DO_NOT_TRACK=1` (or `send_anonymous_usage_stats: false`) keeps `user_id` out.

## What Phase 6 needs to know

> Phase 6 has since been built, and this section is kept as the brief it was written
> to be. What was done with it, and where it differs, is in
> [AUTOMATION.md](AUTOMATION.md). Two differences matter: the job **stops** when a
> landing fails and does not build on a partial month (point 1 below allowed the
> build to run), and 2018-07 has been landed, by the job, so the months still to come
> are 2018-08 to 2018-10.

**Order of operations for a scheduled run.** One landing per run, then one build:

```powershell
python ingestion\load_bronze.py --from 2018-07 --through 2018-07 --skip-dimensions
```

```powershell
dbt source freshness
```

```powershell
dbt build
```

1. **Load first.** The loader is idempotent, so a retry is safe. If it fails half-way,
   the build can still run: the fact handles a partial month and
   `bronze__order_months_are_complete` warns.
2. **`dbt build` does the rest in the right order by itself**: seed, staging,
   snapshots, dimensions, `obt_orders`, fact, with each model's tests right after it.
   Do not split it into `dbt run` and `dbt test`, and do not build the fact without
   its parents.
3. **Change batches** are a separate, manual event: `dbt snapshot` (or any build)
   before, `simulate_changes.py --batch N`, add the row to the seed dated the first of
   the month after the latest landed month, commit, build. The snapshot only records a
   change that lands between two of its runs.
4. **Remaining months**: 2018-07 (6,292 orders), 2018-08 (6,512), 2018-09 (16) and
   2018-10 (4), in that order, one at a time or as a range; `--from` and `--through`
   take both. Landing them out of order is harmless for the fact (it keys on load time,
   not purchase month) but would break the dating rule for change batches. The last
   two are odd: 2018-09 has 16 orders and one item, and 2018-10 has 4 canceled orders
   and **no items**, so the loader writes no items file for it and the fact gains no
   row. Both are expected; the completeness test allows for it. After 2018-10 nothing
   is left to land, and freshness will warn for good 35 days later.
5. **The first prod run** creates the fact as a full build, since the table does not
   exist. No `--full-refresh` is needed there. On dev it was needed once, because the
   table existed as a plain table.
6. **The equality check** (`scripts/verify-incremental.ps1`) costs a second build of
   19 models. Run it after a landing, weekly, or when the fact's SQL changes; not in
   every scheduled run. It reads `dev_gold` by default: pass `-IncrementalSchema gold`
   to check prod.

**CI in a fresh schema.**

- A build from empty works as far as the fact: the verify script did it eight times
  on 4 December (`dbt seed`, then `dbt run --select +fct_order_items`, 19 models, about
  one minute, on the `ci` target with the prefix `verify`). A full
  `dbt build --target ci` with tests and snapshots in a fresh schema is still
  unverified.
- In a fresh schema the fact is a full build, so CI exercises the full-refresh branch
  of the SQL only. The incremental branch is covered there by its unit test, which
  does not need the table to exist. To exercise a real merge in CI, run
  `dbt build` twice; the second run is incremental and must merge 0 rows.
- Unit tests need the warehouse. They cannot run in today's parse-and-lint CI; they
  will run as part of `dbt build --target ci` once the secrets are in place.
- Clean up with `dbt run-operation drop_ci_schemas --target ci`
  ([macros/drop_ci_schemas.sql](../macros/drop_ci_schemas.sql)): it drops
  `<prefix>_silver`, `_gold` and `_snapshots` and refuses to run on any other target.
- `sqlfluff` lints the incremental model with the offline templater as it is; no
  stand-in was needed for `is_incremental()` or `this`.
- Slim CI (`state:modified+`) with `--defer` will make the fact in a pull request's
  schema a full build of its own; that is fine, and cheap at this size.
