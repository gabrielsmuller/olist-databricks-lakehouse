# Bronze: getting the raw data into the lakehouse

Bronze is the first layer of the medallion design: the source data, exactly as it
arrived, stored as tables. No cleaning, no renaming, no typing. Its job is to be a
faithful, queryable copy that every later layer can be rebuilt from.

This page covers how to run the load, how it is designed and why, what ended up in the
tables, and what the raw data really looks like.

## Run it

Prerequisites: [SETUP.md](SETUP.md) steps 1 to 7, with the Kaggle zip at
`data\raw\archive.zip` and the environment variables loaded.

```powershell
. .\scripts\load-env.ps1
```

```powershell
python ingestion\load_bronze.py --through 2018-05
```

That is the load this project starts from. Other forms:

| Command | What it does |
|---------|--------------|
| `python ingestion\load_bronze.py --through 2018-05 --dry-run` | Prints the files and row counts it would load. Connects to nothing. |
| `python ingestion\load_bronze.py --from 2018-08 --through 2018-08 --skip-dimensions` | Lands one more month of orders, items, payments and reviews, from the PC. Since Phase 6 the scheduled job does this ([AUTOMATION.md](AUTOMATION.md)); see the note under the table. |
| `python ingestion\load_bronze.py --from 2018-08 --through 2018-09 --skip-dimensions` | Lands a range of months. |
| `python ingestion\load_bronze.py --from 2018-08 --through 2018-08 --skip-dimensions --only orders` | Lands one table of the month and leaves the rest for a later run. For testing how the models cope with a month that arrives in pieces; see below. |
| `python ingestion\load_bronze.py --all-months` | Loads everything. Leaves nothing to land later. |
| `python ingestion\simulate_changes.py --batch 3` | Appends the next batch of synthetic seller and product changes. Add its row to `seeds/change_batches.csv`. |

Landed so far: purchases through **2018-07**, and change batches 1 and 2 (see
[What is in bronze](#what-is-in-bronze)).

**The scheduled job lands the remaining months** (Phase 6,
[AUTOMATION.md](AUTOMATION.md)); the PC loader is no longer the normal way. If you
land a staged month from the PC anyway, nothing breaks: both programs produce the same
files, so the job finds that month in bronze with the expected row counts and moves on
to the next. Do not do it while a job run is in progress, and remember that the build
is then yours to run too.

Either `--through` or `--all-months` is required, so that nobody loads the held-back
months by accident. `--from` defaults to the earliest month in the data.

Then check the result from dbt:

```powershell
dbt source freshness
```

```powershell
dbt test --select "source:*"
```

Most of the time goes to uploading (about 100 MB in 85 files), so it depends on your
connection. A re-run that found everything already loaded took 65 seconds. The SQL
warehouse only works for a few seconds per table.

**If a run fails part-way, run the same command again before running dbt.** The tables
are loaded one after another, so a failed run can leave a month's orders in bronze
without their items, payments or reviews. Re-running completes it; what is already
loaded is skipped.

If dbt does run on a half-landed month, nothing breaks and nothing is lost: the test
[bronze__order_months_are_complete](../tests/bronze__order_months_are_complete.sql)
warns and names the missing files, the models are built from what has arrived, and the
incremental fact picks the rest up on the run after the load is completed. This was
done on purpose with `--only` when 2018-06 was landed
([INCREMENTAL.md](INCREMENTAL.md#the-proof)).

## How it works

```text
data/raw/archive.zip          your machine
        |  read the 9 CSVs, cut the order tables into one file per month
        v
/Volumes/<catalog>/bronze/landing/<table>/<file>.csv     Unity Catalog volume
        |  COPY INTO (run on the SQL warehouse)
        v
<catalog>.bronze.<table>                                  Delta tables
        |  declared in models/staging/_bronze__sources.yml
        v
dbt: source('bronze', '<table>'), tests, freshness
```

The code is in three files:

- [ingestion/load_bronze.py](../ingestion/load_bronze.py): decides which files to make
  and drives the load.
- [ingestion/simulate_changes.py](../ingestion/simulate_changes.py): the synthetic
  change batches.
- [ingestion/olist_common.py](../ingestion/olist_common.py): everything that talks to
  Databricks (upload, `CREATE TABLE`, `COPY INTO`).

### The concepts, briefly

**Volume.** A Unity Catalog volume is a governed folder for files. It sits in the same
catalog > schema hierarchy as tables (`workspace.bronze.landing`) and is addressed by a
path, `/Volumes/workspace/bronze/landing/...`. Tables hold rows; volumes hold files.
Free Edition blocks most outbound internet access, so Databricks cannot download the
dataset itself: the files have to be pushed in, and a volume is where they land. The
loader uploads through the Files API using the Databricks SDK for Python.

**Delta table.** Delta is the default table format on Databricks: Parquet data files
plus a transaction log. The log is what turns a pile of files into a table with
database behaviour: a load either fully happens or does not, readers never see a
half-written load, and every change is recorded (`describe history <table>` lists
them). All bronze tables are Delta tables, managed by Unity Catalog.

**`COPY INTO`.** A SQL command that loads files from a path into a Delta table. Its
key property is that it remembers which files it has already loaded into that table
and skips them. Run the same command twice and the second run inserts nothing. That is
where this loader's idempotency comes from.

**`read_files`**, the alternative. A table function that reads files in a plain
`select`. It is the better tool for exploring a file, and it works on Free Edition
too, but it has no memory: an `insert into ... select from read_files(...)` run twice
loads the rows twice unless you add your own bookkeeping. `COPY INTO` was chosen
because the bookkeeping is the point.

### Design decisions

**Every source column is a string.** Bronze should never reject or reinterpret a
value. If the warehouse guessed types, the zip prefix `01037` would become the number
`1037`, and one malformed date could fail a whole file. Keeping text keeps the load
boring and moves every cast into the dbt staging models, where it is visible in SQL,
reviewed and tested. The two metadata columns are typed, because the loader creates
them: `_ingested_at` is a timestamp, `_source_file` a string.

**Two metadata columns on every table.**

| Column | Value | Used for |
|--------|-------|----------|
| `_ingested_at` | `current_timestamp()` of the `COPY INTO` that wrote the row (UTC) | Source freshness; "what arrived since the last run" in the incremental model; ordering the versions of a seller or product |
| `_source_file` | Volume path of the CSV, as Databricks reports it: `dbfs:/Volumes/<catalog>/bronze/landing/orders/orders_2018-05.csv` | Tracing a row back to its file; reconciling row counts per file; telling a change batch from the original load |

**Files are re-written before upload, values are not.** The loader parses each CSV with
Python's `csv` module and writes it back out in one fixed dialect (UTF-8 without a
byte-order mark, a quote inside a field doubled). The values are untouched. This lets
one set of `COPY INTO` options read every file, and it is required for the reviews
file, where 3,852 comments contain line breaks: one record spans several lines, so the
file cannot be split by line and must be read in multi-line mode.

**Bronze is append-only.** Nothing is updated or deleted. A changed seller is a new
row, not an edit.

### Why slices

The Olist dataset is a static export. Loaded in one go, it would give the rest of the
project nothing to react to: an incremental model would never see a new row, source
freshness would never change, and a history-tracking snapshot would have one version
of everything. So the loader pretends the data arrives over time:

- **`orders` is cut by purchase month**: `orders_2017-01.csv`, `orders_2017-02.csv`, ...
- **`order_items`, `order_payments` and `order_reviews` follow their order.** They have
  no purchase date of their own, so each row goes into the slice of the order it
  belongs to. A review written in July for an order placed in May is in
  `order_reviews_2018-05.csv`. So once a run has finished, every landed month is
  complete: no order is missing its items, payments or reviews, and relationship tests
  hold on bronze at any cutoff. This is true only of a finished run. The four tables are
  loaded by four separate statements, one after another, so while a run is in progress
  (or after one failed) orders can be present without their children.
- **The four tables of one month do not share an `_ingested_at`.** Each `COPY INTO`
  stamps its own time, seconds or minutes apart. A model that picks up "rows that
  arrived since my last run" must apply that filter to each table by its own
  `_ingested_at`, and must not assume a month's items arrived at the same instant as
  its orders.
- **The month is plain text.** It is the first seven characters of
  `order_purchase_timestamp` exactly as written in the CSV (`2018-05-17 10:32:11` gives
  `2018-05`). The file gives local times with no time zone, and the loader applies
  none. Staging should cast that column to a timestamp without shifting it; converting
  it to another time zone would move orders placed around midnight at a month boundary
  into a different month from the slice they were landed in.
- **The other five tables load in full**, once: `customers`, `sellers`, `products`,
  `geolocation`, `product_category_name_translation`. They describe things, not events.

One simplification to know about: `customers` has one row per order (see the traps
below), so strictly it is order-grain too. It is loaded in full anyway, which means
bronze holds customer records for orders that have not landed yet. Nothing breaks,
because every order's customer exists; a model that counts customers should start from
orders, not from this table.

**The cutoff.** The first load is `--through 2018-05`. Five months were held back:

| Month | Orders | Status |
|-------|-------:|--------|
| 2018-06 | 6,167 | Landed on 4 December 2026 (Phase 5b), in three steps |
| 2018-07 | 6,292 | Landed on 8 December 2026 (Phase 6), by the scheduled job's first landing run |
| 2018-08 | 6,512 | Held back, staged in the `upstream` volume for the job |
| 2018-09 | 16 | Held back, staged |
| 2018-10 | 4 | Held back, staged |

That was 18,991 orders (19%) to land one month at a time and exercise the incremental
model; 6,532 remain for the scheduled job ([AUTOMATION.md](AUTOMATION.md)). The data
runs from 2016-09 to 2018-10 and has no orders in 2016-11, so there are 25 monthly
slices in all: 22 loaded and 3 held back.

### Idempotency

Running the same load twice does not duplicate rows, for two independent reasons:

1. `COPY INTO` skips files it has already loaded into the table.
2. The loader names files deterministically, so a re-run asks for the same files.

The upload step also skips a file that is already in the volume with the same size,
but that only saves time; it is not what protects the table.

**Landing files are write-once.** The Databricks documentation says `COPY INTO` skips
files already loaded but does not spell out how it recognises one. Tested on this
workspace with a scratch table: after a file was loaded, different content uploaded
under the same name was **not** loaded (0 rows inserted). Replacing a file would
therefore leave the volume and the table disagreeing, silently. The loader refuses to
do it: if a file of the same name is already in the volume with a different size, it
stops with an error and changes nothing. New data must arrive under a new file name,
which is what the month slices and numbered change batches do.

#### Redoing a table

If a source file really has to be replaced (a corrected download, say), redo that
table from scratch:

1. Drop the bronze table, for example `drop table workspace.bronze.orders`.
2. Delete its folder in the volume (Catalog > `bronze` > `landing` in the workspace UI).
3. Run the loader again.

Dropping matters because the record of loaded files belongs to the table. In the same
scratch test, a table that was dropped and created again loaded the file afresh, and
so did `create or replace table`. This is observed behaviour, not a documented
guarantee.

### Simulated changes to sellers and products

`simulate_changes.py --batch N` makes a small batch of invented changes and appends it:

- 20 sellers "move": zip prefix, city and state are replaced by those of another real
  seller in a different city, so the new address is a real, consistent place.
- 30 products are "re-categorised" into another existing category.

The changed rows are complete rows in a new file (`sellers_changes_batch_001.csv`),
loaded with the same `COPY INTO`. Afterwards those ids have two rows in bronze, the
original and the newer one. Which row is current is decided downstream: staging takes
the latest `_ingested_at` per id (Phase 3).

How this feeds the SCD2 snapshot (Phase 5): a dbt snapshot does not read history out of
bronze. Each time it runs it compares the current rows with what it stored last time
and records what changed. So history appears only when a change lands *between two
snapshot runs*. Batch 1 landed before any snapshot exists, so the first snapshot will
simply see those sellers and products in their changed state. The order that produces
history is: run the snapshot, apply `--batch 2`, run the snapshot again. Batch 1's
purpose here was to prove the mechanism and to give staging a real duplicate to
resolve. Batch 2 was applied in that order in Phase 5b, and the snapshots recorded it
([GOLD.md](GOLD.md#dbt-snapshots-and-why-the-dimensions-are-not-built-on-them)).

Since Phase 5a the snapshot is no longer the only reader of this history. Because
bronze keeps both rows, the type 2 dimensions are derived from bronze directly, so
batch 1's "before" values are in gold even though no snapshot ever saw them. Bronze
records when a row arrived, not when the change took effect; that date comes from
`seeds/change_batches.csv`, which needs a new row whenever a batch is applied (a test
fails otherwise). See [GOLD.md](GOLD.md#history-type-2-dimensions).

Batches are deterministic (batch 1 always changes the same 20 sellers and 30 products)
and cumulative (batch 2 starts from the state batch 1 left), so they must be applied in
order: the script refuses batch N if batch N-1 is not in bronze. Batches 1 and 2 have
been applied (effective 2018-06-01 and 2018-07-01). They share no seller or product, so
no id has three versions yet.

**These changes are synthetic.** They never happened at Olist; they exist so the
history-tracking code has history to track. Any analysis of seller location or product
category on this copy should keep that in mind.

## What is in bronze

**Now** (8 December 2026, after the scheduled job of Phase 6 landed 2018-07):

| Bronze table | Rows | Files |
|--------------|-----:|------:|
| `orders` | 92,909 | 22 |
| `order_items` | 105,401 | 22 |
| `order_payments` | 97,168 | 22 |
| `order_reviews` | 92,718 | 22 |
| `sellers` | 3,135 (3,095 + 2 batches of 20) | 3 |
| `products` | 33,011 (32,951 + 2 batches of 30) | 3 |

The three tables loaded once are unchanged. Still held back: 6,532 orders, 7,249
items, 6,718 payments, 6,506 reviews, in three months. Their files wait in a second
volume, `bronze.upstream`, from which the job takes one month per run. The job checked
each July file against the row count recorded when it was staged (6,292 orders, 7,092
items, 6,507 payments, 6,269 reviews). Before that, on 4 December, Phase 5b had landed
2018-06 from the PC (6,167 orders, 7,078 items, 6,419 payments, 6,147 reviews).

**After the first load** (`--through 2018-05`) and change batch 1, the state the rest of
this page describes. "Source rows" is
the number of data rows in the Kaggle CSV, counted with a CSV parser.

| Bronze table | Kaggle file | Source rows | Rows in bronze | Files |
|--------------|-------------|------------:|---------------:|------:|
| `customers` | `olist_customers_dataset.csv` | 99,441 | 99,441 | 1 |
| `geolocation` | `olist_geolocation_dataset.csv` | 1,000,163 | 1,000,163 | 1 |
| `product_category_name_translation` | `product_category_name_translation.csv` | 71 | 71 | 1 |
| `sellers` | `olist_sellers_dataset.csv` | 3,095 | 3,115 (3,095 + 20 changes) | 2 |
| `products` | `olist_products_dataset.csv` | 32,951 | 32,981 (32,951 + 30 changes) | 2 |
| `orders` | `olist_orders_dataset.csv` | 99,441 | 80,450 | 20 |
| `order_items` | `olist_order_items_dataset.csv` | 112,650 | 91,231 | 20 |
| `order_payments` | `olist_order_payments_dataset.csv` | 103,886 | 84,242 | 20 |
| `order_reviews` | `olist_order_reviews_dataset.csv` | 99,224 | 80,302 | 20 |

Held back for later: 18,991 orders, 21,419 items, 19,644 payments, 18,922 reviews.
Loaded plus held back equals the source count for each of the four tables.

How this was checked (3 December 2026): the loader compares, for every file, the rows
it read locally with `count(*)` for that file in bronze, and fails if any differ; all 85
files matched. A second run of the same command, and of change batch 1, inserted 0 rows
into every table. `dbt source freshness` passed for the four tables it checks and all 65
source tests passed.

Orders per purchase month (the size of each slice):

| Month | Orders | Month | Orders | Month | Orders |
|-------|-------:|-------|-------:|-------|-------:|
| 2016-09 | 4 | 2017-07 | 4,026 | 2018-03 | 7,211 |
| 2016-10 | 324 | 2017-08 | 4,331 | 2018-04 | 6,939 |
| 2016-12 | 1 | 2017-09 | 4,285 | 2018-05 | 6,873 |
| 2017-01 | 800 | 2017-10 | 4,631 | 2018-06 | 6,167 (landed in Phase 5b) |
| 2017-02 | 1,780 | 2017-11 | 7,544 | 2018-07 | 6,292 (landed in Phase 6) |
| 2017-03 | 2,682 | 2017-12 | 5,673 | 2018-08 | 6,512 (held back) |
| 2017-04 | 2,404 | 2018-01 | 7,269 | 2018-09 | 16 (held back) |
| 2017-05 | 3,700 | 2018-02 | 6,728 | 2018-10 | 4 (held back) |
| 2017-06 | 3,245 | | | | |

## What the raw data really looks like (the traps)

The plan lists four known traps. Each was checked against the full CSVs (all months,
before any change batch). The source tests in
[_bronze__sources.yml](../models/staging/_bronze__sources.yml) assert only what holds.

### 1. `customer_id` is not a person

| Fact | Number |
|------|-------:|
| Rows in customers | 99,441 |
| Distinct `customer_id` | 99,441 |
| Distinct `customer_unique_id` | 96,096 |
| People with more than one `customer_id` | 2,997 |
| Most `customer_id`s for one person | 17 |

`customer_id` is generated per order: `orders.customer_id` is unique too, so customers
and orders are one-to-one. The person is `customer_unique_id`. Counting customers by
`customer_id` overstates them by 3,345 and makes repeat purchases invisible.
Tested: `customer_id` unique and not null; `customer_unique_id` not null (no unique
test, since it repeats by design). `dim_customer` will be keyed on `customer_unique_id`.

### 2. `review_id` is not unique

| Fact | Number |
|------|-------:|
| Rows in order_reviews | 99,224 |
| Distinct `review_id` | 98,410 |
| `review_id`s that appear more than once | 789 (at most 3 times) |
| Orders with more than one review | 547 (at most 3) |
| Orders with no review | 768 |
| Reviews pointing to a missing order | 0 |

The same review can be attached to several orders, and one order can have several
reviews. The only combination that is unique is `(review_id, order_id)`, and that is
what is tested. Staging will have to choose one review per order where a model needs
order grain.

### 3. Several payments per order

| Fact | Number |
|------|-------:|
| Rows in order_payments | 103,886 |
| Orders with at least one payment | 99,440 |
| Orders with more than one payment | 2,961 |
| Most payments on one order | 29 |
| Orders with no payment | 1 |

`(order_id, payment_sequential)` is unique and is what is tested. Joining payments
directly to order items multiplies rows (3 items x 2 payments = 6 rows, and both the
item prices and the payment values are then double-counted), so payments are summed to
one row per order before they meet the fact table. `payment_type` also contains three
rows of `not_defined`, which the accepted-values test allows because it is real.

### 4. Many geolocation rows per zip prefix

| Fact | Number |
|------|-------:|
| Rows in geolocation | 1,000,163 |
| Distinct zip prefixes | 19,015 |
| Most rows for one prefix | 1,146 |
| Rows that exactly duplicate another row | 261,831 |
| Prefixes with more than one city/state spelling | 8,559 |
| Prefixes that map to more than one state | 8 |
| Customer zip prefixes missing from the table | 157 |

The table is a list of points, not a lookup. It must be collapsed to one row per prefix
(an average position and one chosen city name) before joining, and the join must be a
left join, because some customer prefixes have no point at all. Only "prefix is not
null" is tested on the raw table.

### Other things found on the way

- `orders.order_id` is unique, and `(order_id, order_item_id)` is unique in items.
- 775 orders have no items, so an inner join from orders to items drops them. By
  status: 603 unavailable, 164 canceled, 5 created, 2 invoiced, 1 shipped.
- Every item's product and seller exists; every item, payment and review points to an
  existing order. These hold at any cutoff and are tested as relationships.
- 610 products have no category, and two categories (`pc_gamer`,
  `portateis_cozinha_e_preparadores_de_alimentos`) have no English translation.
- Two product columns keep the dataset's typo: `product_name_lenght`,
  `product_description_lenght`. Bronze keeps them; staging will rename them.
- Empty CSV fields arrive as SQL `null`, not as empty strings.
- After a change batch, `seller_id` and `product_id` repeat in bronze by design, so they
  are tested as unique per source file.

## Source freshness

`dbt source freshness` computes, per table, the time since `max(_ingested_at)` and
compares it with thresholds set in the sources file:

| Tables | Check | Why |
|--------|-------|-----|
| `orders`, `order_items`, `order_payments`, `order_reviews` | Warn after 35 days. No error threshold | New months are meant to land about monthly; 35 days without one means a landing is late |
| `sellers`, `products` | Off | They change only through irregular change batches, so there is no schedule to be late against |
| `customers`, `geolocation`, `product_category_name_translation` | Off | Loaded once; a check could only ever raise a false alarm |

Freshness is measured on `_ingested_at`, the load time, not on a business date. The
order dates end in 2018 and would always look years stale; what a pipeline needs to
know is whether a batch has landed recently.

**What the warning means here.** In a real pipeline a stale source means the feed is
broken. This dataset is a finite export that is landed by hand, so a warning means
only "nobody has landed a month for 35 days". It will appear:

- 35 days after any landing with no landing since. The latest landing (2018-06) was on
  4 December 2026, so the four order tables start to warn on 8 January 2027 unless
  another month lands before then.
- For good, 35 days after the last month (2018-10) has been landed, because nothing
  is left to land.

That is why there is no error threshold: `dbt source freshness` exits successfully on
a warning, so a scheduled job is never red purely because time has passed. The
warning stays visible as a reminder that bronze is behind. To clear it, land the next
month.

The thresholds were reviewed in Phase 5b, with data landing again, and kept; the
before-and-after output and the reasoning are in
[INCREMENTAL.md](INCREMENTAL.md#source-freshness). One thing freshness cannot see is a
month that is half landed: each table is measured alone, so all four pass while one is
a load behind. The test `bronze__order_months_are_complete` covers that. Once everything has landed it is permanent and can be read as "this source is
complete"; turning the check off at that point is a reasonable choice for Phase 6.
