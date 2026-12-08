# The dashboard

The last step of the pipeline: a Databricks **AI/BI dashboard** that reads the `gold`
schema and shows three pages, sales, delivery delays and review scores. Like the job
and the models, it is defined in files in this repository and sent to the workspace by
a script.

> **Status on 8 December 2026.** The dashboard is deployed as a **draft** and the
> workspace copy equals the committed file. Every query behind it was run on the
> warehouse and every headline number was reconciled with gold
> ([below](#reconciliation)). It has **not been seen rendered**: no browser session
> was available to the build, so layout, number formats and the date filter are
> unverified until the owner opens it. The list is under
> [What was run](#what-was-run-and-what-was-not).

## The pieces

| File | What it is |
|------|------------|
| [dashboards/olist_sales.lvdash.json](../dashboards/olist_sales.lvdash.json) | The dashboard: datasets, pages, widgets. The format Databricks exports and imports |
| [dashboards/queries/](../dashboards/queries/) | The SQL of each dataset, one readable file per dataset. Edit these |
| [scripts/deploy_dashboard.py](../scripts/deploy_dashboard.py) | Sends the definition to the workspace (creates or updates the draft) and compares |
| [models/marts/_exposures.yml](../models/marts/_exposures.yml) | Tells dbt the dashboard exists and which models it reads |

## How an AI/BI dashboard is built

Three ideas are enough to read the JSON file.

**A dataset is a SQL query.** The dashboard has four. A dataset is not a table and
stores nothing: its query runs on the SQL warehouse when someone opens the dashboard.

**A widget draws columns of one dataset, and does the aggregation itself.** A widget
lists *fields*, each a column or an aggregate of one, such as `SUM(sales_value)` or
`DATE_TRUNC("MONTH", purchase_date)`. Databricks wraps the dataset's query in an outer
query that groups by the plain fields and computes the aggregates. So the dataset says
*which rows count*, and the widget says *how they are summed up*. In the file:

```json
"queries": [{"name": "main_query", "query": {
    "datasetName": "sales_orders",
    "fields": [
        {"name": "monthly(purchase_date)", "expression": "DATE_TRUNC(\"MONTH\", `purchase_date`)"},
        {"name": "sum(sales_value)", "expression": "SUM(`sales_value`)"}],
    "disaggregated": false}}]
```

is "revenue by month": group the dataset by month, sum `sales_value`.

**A filter narrows the datasets, before the widgets aggregate.** The date filter is
attached to the `purchase_date` column of all four datasets, on a special page of
type *global filters*, so it acts on every page at once. Because it removes rows
before the aggregation, every number is recomputed for the chosen dates.

That last point decides how the datasets are written. A dataset that returned "late
rate per month", already divided, could not be filtered correctly: the dashboard would
have to average monthly rates, and an average of averages gives a month of 4 orders
the same weight as a month of 7,000. So **the datasets return one row per order (or
per day and category) with plain, additive columns, and every ratio is computed by the
widget** over whatever rows the filter left:

| Ratio | How the widget computes it | Why it is exact |
|-------|----------------------------|-----------------|
| Average order value | `AVG(sales_value)` | One row per order, so the average of the rows is revenue / orders |
| Late rate | `AVG(late_order)` | `late_order` is 1 for a late order and 0 otherwise, so its average is late orders / all orders in the dataset |
| Average score | `AVG(review_score)` | One row per reviewed order |

## The datasets

| Dataset | Grain (one row per) | Reads | Rows now |
|---------|---------------------|-------|---------:|
| [`sales_orders`](../dashboards/queries/sales_orders.sql) | order that counts as a sale | `gold.obt_orders` | 91,777 |
| [`delivered_orders`](../dashboards/queries/delivered_orders.sql) | delivered order with a delivery date | `gold.obt_orders` | 90,119 |
| [`reviewed_orders`](../dashboards/queries/reviewed_orders.sql) | order with a review | `gold.obt_orders` | 92,169 |
| [`sales_by_category`](../dashboards/queries/sales_by_category.sql) | purchase day and product category | `gold.fct_order_items`, `gold.dim_product` | 6,208 |

**Gold only.** No query reads silver or bronze; the deploy script refuses a query that
names any schema but `gold`. Gold is the layer the tests and contracts guard, and a
dashboard that reached below it would show numbers nothing has checked.

**Grain, and why there are four datasets and not one join.** Everything about an
*order* (its value, whether it was late, its review score) comes from `obt_orders`,
which has exactly one row per order, so a sum cannot count an order twice. The one
chart that needs *products* cannot use that table: an order can hold items of several
categories. It reads the fact, at item grain, and sums `item_total_value`, which is a
measure of the item itself. Joining `obt_orders` to the fact and summing an order-level
column would repeat each order once per item; that join appears nowhere. The join that
does appear, fact to `dim_product` on `product_key`, cannot multiply rows because the
key is unique in the dimension, and it reports each item under the category its
product had **on the day of the sale** (the dimension is type 2,
[GOLD.md](GOLD.md#history-type-2-dimensions)).

Each dataset states its rule in its `where` clause, so "which orders does this number
include" is answered by reading four lines of SQL.

## Metric definitions

All metrics are placed in time by **`purchase_date`**, the day the order was placed.
A late delivery in March of an order bought in February belongs to February.

| Metric | Definition | Orders included |
|--------|------------|-----------------|
| Revenue | Sum of `total_order_value`: item prices plus freight, BRL | Sales orders |
| Orders | Count of orders | Sales orders |
| Average order value | Revenue / orders | Sales orders |
| Revenue by product category | Sum of `item_total_value` of the items, by category when sold | Items of sales orders |
| Delivered orders | Count of orders | Delivered, with a delivery date |
| Late rate | Orders delivered after the estimated date / delivered orders | Delivered, with a delivery date |
| Days to deliver | Average calendar days from purchase to arrival | Delivered, with a delivery date |
| Days promised | Average calendar days from purchase to the estimated date | Delivered, with a delivery date |
| Days late | Arrival date minus estimated date: positive late, 0 on the day, negative early | Delivered, with a delivery date |
| Reviewed orders | Count of orders with a review | Every status |
| Average score | Average `review_score` (1 to 5) | Every status |
| Average score, on time / late | The same, for orders delivered on time or early / late | Reviewed and delivered |

### Unfinished orders, metric by metric

`gold` filters nothing: canceled and undelivered orders are in `obt_orders` with their
status, and each metric has to decide. Counts are from the data landed now.

| Orders | How many | Sales | Delivery | Reviews |
|--------|---------:|-------|----------|---------|
| Canceled | 522 (430 with items, worth 99,550.76) | **Out.** The sale did not happen | Out. Nothing arrived; the 6 canceled orders in the full dataset that carry a delivery date are not deliveries | **In**, if reviewed (505 are). Shown as "Not delivered" |
| Unavailable | 602 (6 with items, 2,140.49) | **Out.** The seller could not supply it | Out | **In**, if reviewed (589) |
| Shipped, invoiced, processing, approved | 1,653 | **In.** The customer bought; the parcel is on its way | **Out.** It cannot be late or on time yet | In, if reviewed |
| Created | 5 (no items) | Out: no basket value | Out | In, if reviewed (3) |
| Any status, no item rows | 696 in all, 8 of them not canceled or unavailable | Out: `total_order_value` is null, there is nothing to add, and average order value stays revenue / orders | Not affected | In, if reviewed |
| Delivered, no delivery date | 8 | In | **Out.** No date, no measure | In, if reviewed |

Three consequences worth knowing when reading the pages:

- **Revenue here is "booked" revenue**, not delivered revenue. It includes 304,104.95
  of orders that had not arrived when the source data was extracted.
- **The late rate of the newest months is understated.** Orders still on their way are
  not counted, and the ones that take longest to arrive are the likeliest to be late.
  The gap is small in this data (74 of July 2018's 6,292 orders were still open) but
  it is the kind of bias a live dashboard always has at its right-hand edge.
- **Reviews include orders that never arrived**, which is why the page shows "Not
  delivered" as its own bar: 2,675 reviewed orders, average score 1.73. Strictly the
  bar means "no measured delivery": it also holds the 8 orders with status delivered
  and no delivery date (average 4.5), too few to move it.

This differs slightly from the example queries in [GOLD.md](GOLD.md#example-queries),
which count sales orders without requiring items. The dashboard adds `has_items`, which
drops 8 more orders and no revenue.

### Partial months

The dashboard hard-codes no date and no total: every figure comes from whatever gold
holds. Gold holds what the scheduled job has landed, so **the pages change every
Monday** until the last held-back month is in, and some months on the charts are
thin for reasons that have nothing to do with the business:

- **The first months.** The source has 4 orders in 2016-09, 324 in 2016-10, none in
  2016-11 and 1 in 2016-12. The first full month is 2017-01.
- **The newest month.** Bronze is landed one purchase month at a time, so a landed
  month is complete relative to the source. But the source itself ends in fragments:
  2018-09 has 16 orders and 2018-10 has 4. When the job lands them the monthly charts
  will end in a cliff. The last full month in the source is 2018-08.
- **A month is "complete" only as of the extract.** Statuses, delivery dates and
  reviews are as the source knew them; nothing arrives later.

The tile **Latest purchase date** on the sales page shows how far the data reaches, and
the date filter is the tool for cutting the thin ends off (2017-01-01 to the end of
the last full month). The cliff is shown, not hidden, on purpose: a rule such as "drop
months under 100 orders" would be a hard-coded opinion inside the dataset.

### Other choices

- **Top ten categories are ranked over all landed data**, not over the filtered dates,
  and the rest are grouped as "all other categories". The bars stay the same ten when
  the filter moves; only their lengths change.
- **State means destination.** `obt_orders.customer_state` is the address of that
  order, corrected from the zip prefix ([GOLD.md](GOLD.md#addresses)). Small states
  (RR has 41 delivered orders) give noisy late rates.
- **The delay axis is capped at -30 and +30 days.** 2,613 orders arrived 30 or more
  days early and 358 arrived 30 or more days late (one of them 188); they sit on the
  end bars.
- **"On time" includes early.** 82,953 orders arrived before the estimated date and
  1,025 on it; the estimate is generous (25.0 days promised against 12.8 taken).

## The pages

| Page | Tiles | Charts |
|------|-------|--------|
| Sales | Revenue; orders; average order value; latest purchase date | Revenue by month; orders by month; average order value by month; revenue by product category; revenue by customer state |
| Delivery delays | Delivered orders; late rate; days to deliver; days promised | Late rate by month; days to deliver against days promised; distribution of days late; late rate by customer state |
| Review scores | Reviewed orders; average score; average score on time; average score late | Orders by score; average score by month; average score by delivery outcome; average score by days late |
| (Filters) | | Purchase date range, applied to all pages |

Twelve tiles, thirteen charts, one filter.

## Reconciliation

Each headline number was computed twice on 8 December 2026, with gold holding
purchases through **2018-07-31**: once as the dashboard does (the widget's aggregate
over the dataset's query, the "Dashboard" column) and once with the plain query below,
written against gold without looking at the dataset. **The numbers will differ after
the next scheduled landing**; the queries will still agree with the tiles.

| Tile | Dashboard | Plain SQL on gold | Query |
|------|----------:|------------------:|-------|
| Revenue (BRL) | 14,738,387.06 | 14,738,387.06 | 1 |
| Orders | 91,777 | 91,777 | 1 |
| Average order value (BRL) | 160.59 | 160.59 | 1 |
| Latest purchase date | 2018-07-31 | 2018-07-31 | 2 |
| Revenue, all categories summed | 14,738,387.06 | 14,738,387.06 | 3 |
| Delivered orders | 90,119 | 90,119 | 4 |
| Late rate | 6.81% (0.06814) | 6.81% (6,141 late) | 4 |
| Days to deliver | 12.84 | 12.84 | 4 |
| Days promised | 24.98 | 24.98 | 4 |
| Reviewed orders | 92,169 | 92,169 | 5 |
| Average score | 4.075 | 4.075 | 5 |
| Average score, on time | 4.283 | 4.283 (83,498 orders) | 6 |
| Average score, late | 2.224 | 2.224 (5,996 orders) | 6 |

The third line is the check across grains: the category chart reads the item-level
fact and the revenue tile reads the order-level table, and they give the same total
to the cent.

```sql
-- 1. sales
select
    count(*) as orders,
    sum(total_order_value) as revenue_brl,
    round(sum(total_order_value) / count(*), 2) as avg_order_value_brl
from gold.obt_orders
where order_status not in ('canceled', 'unavailable') and has_items;
-- 91777 | 14738387.06 | 160.59

-- 2. how far the data reaches
select max(purchase_date) as data_through, count(*) as all_orders
from gold.obt_orders;
-- 2018-07-31 | 92909

-- 3. the same revenue from the item-level fact
select
    sum(item_total_value) as revenue_brl,
    count(*) as items,
    count(distinct order_id) as orders
from gold.fct_order_items
where order_status not in ('canceled', 'unavailable');
-- 14738387.06 | 104884 | 91777

-- 4. delivery
select
    count(*) as measured_orders,
    count_if(is_late) as late_orders,
    round(100 * count_if(is_late) / count(*), 2) as late_pct,
    round(avg(days_to_deliver), 2) as avg_days_to_deliver,
    round(avg(estimated_days_to_deliver), 2) as avg_days_promised
from gold.obt_orders
where has_delivery_measures;
-- 90119 | 6141 | 6.81 | 12.84 | 24.98

-- 5. reviews
select count(*) as reviewed_orders, round(avg(review_score), 3) as avg_score
from gold.obt_orders
where has_review;
-- 92169 | 4.075

-- 6. reviews against delay
select is_late, count(*) as reviewed_orders, round(avg(review_score), 3) as avg_score
from gold.obt_orders
where has_review and has_delivery_measures
group by is_late;
-- true  | 5996  | 2.224
-- false | 83498 | 4.283
```

The same comparison was repeated with a date range, purchases from 2018-01-01 to
2018-06-30, to check that the ratios stay right under a filter: the range was applied
to the dataset queries on one side and added to the `where` of the plain queries on
the other. Both gave revenue 6,556,380.41 (also from the fact), 40,876 orders, average
order value 160.40; 40,270 delivered, late rate 8.63%, 13.24 days against 25.11
promised; 40,884 reviewed, average score 4.037, 4.271 on time and 2.128 late.

How the "Dashboard" column was obtained is a limit of this check: the dashboard was
not open, so each widget's fields were run as a SQL query around its dataset's query
by a script, which is how a dashboard is understood to compute them. What the tiles display
on screen has not been compared.

## Deploying

```powershell
. .\scripts\load-env.ps1
```

```powershell
python scripts\deploy_dashboard.py
```

It finds the dashboard by its name ("Olist: sales, delivery and reviews"), creates it
in your home folder or overwrites its draft, reads it back and compares it with the
file. It can be repeated; nothing is duplicated. The other modes:

| Command | What it does |
|---------|--------------|
| `--dry-run` | Reads and validates the files. Connects to nothing |
| `--check` | Compares the workspace draft with the repository. Changes nothing |
| `--sync` | Copies `dashboards/queries/*.sql` into the JSON, after editing a query. Connects to nothing |
| `--pull` | The other direction: overwrites the JSON and the `.sql` files with the workspace draft, to keep edits made in the UI |

**Why the queries are in two places.** The JSON stores a query as a list of lines
inside a string, hard to read and worse to review. The `.sql` files are the readable
copy and the one to edit; the script refuses to deploy while the two differ.

**Changing a chart** is easiest in the UI: edit the draft, then `--pull`, read the
diff, commit. **Changing a query** is easiest in the `.sql` file: edit, `--sync`,
deploy.

**No catalog in the file.** Queries say `gold.obt_orders`. The catalog comes from
`DATABRICKS_CATALOG` and is passed to the API as the datasets' default, as the
warehouse id is looked up at deploy time. Nothing in the repository names the
workspace, and the script prints neither the host nor the dashboard's id, URL or
folder (the folder contains the owner's user name).

The API was tried on Free Edition with the personal access token the project already
uses: list, create, read, update and move to trash all worked, so no extra token scope
is needed. Publishing through the API was not tried.

## Draft, published, shared

A dashboard has a **draft**, which only people who can edit it see, and optionally a
**published** copy, a frozen version for viewers. Deploying touches the draft only.
The script never publishes and never changes permissions, so as deployed the dashboard
is visible to its owner (and to workspace admins, which on Free Edition is the same
person).

None of this was clicked through during the build, so the labels below may differ
slightly from what the screen shows. To publish, in the workspace: **Dashboards**, open *Olist: sales, delivery and
reviews*, then **Publish** at the top right. The dialog asks one thing that matters:

- **Share data permissions (embed credentials)**: viewers see the data through *your*
  access to `gold`, without needing any of their own. Leave it on only if you intend
  to show the dashboard to someone.
- With it off, each viewer needs their own `SELECT` on the gold tables.

Publishing alone shares nothing: nobody is given access. Sharing is the separate
**Share** button, where people are added by name. Do not use an "anyone in my
account" or public-link option unless you mean it; this project needs neither. After a
later deploy the published copy stays as it was until you press **Publish** again.

## Screenshots for the README

None are in the repository yet: taking them needs a signed-in browser, and the build
did not sign in on the owner's behalf. The README therefore shows no image. To add
them:

1. Open the dashboard (draft or published), set the browser window to about 1,400
   pixels wide, and leave the date filter empty.
2. Capture each page, **cropped to the canvas**: no address bar (it shows the
   workspace host), no avatar or user menu.
3. Save as `docs/img/dashboard-sales.png`, `docs/img/dashboard-delivery.png` and
   `docs/img/dashboard-reviews.png`.
4. In `README.md`, under "The dashboard", add
   `![Sales page](docs/img/dashboard-sales.png)` and the two others.

## The exposure

[models/marts/_exposures.yml](../models/marts/_exposures.yml) declares the dashboard
to dbt with the three models its queries read. `dbt ls --select
+exposure:olist_sales_dashboard` lists everything upstream of it, and the docs site
draws it as the last node of the lineage. It carries no `url`, because a dashboard's
address contains the workspace host. dbt does not read the dashboard: keeping
`depends_on` in step with the queries is manual.

## What was run, and what was not

**Run (8 December 2026):**

| What | Result |
|------|--------|
| Lakeview API with the project's token: list, create a throwaway draft, read, update, trash | All allowed. The API adds the default catalog and schema to each dataset and `pageType` to a page that lacks one |
| The four dataset queries on the warehouse | All run; row counts in [The datasets](#the-datasets) |
| Every widget's fields as SQL around its dataset (25 widgets with data, and the filter's column on all four datasets) | All run. Every field a chart draws exists in its query |
| Reconciliation with plain SQL on gold | Table above: 13 figures equal |
| The same under a date range, on both sides | Equal |
| `deploy_dashboard.py` | Created the draft; a read-back equals the committed file. `--dry-run`, `--sync`, `--check` and a second deploy (update) run |

**Not run, not seen:**

- **The dashboard on screen.** Nobody has looked at it. Unverified in particular:
  that the widget specifications render as intended (they follow the shapes of
  dashboards exported from Databricks, but the API accepts a definition without
  validating its widgets); the 12-column layout; that the percent format shows 0.068
  as 6.8%; that BRL is accepted as a currency code; how the date tile is displayed;
  the sort order of the bar charts; and that the global date filter drives all four
  datasets.
- **The SQL Databricks really generates for a widget.** The check above used SQL
  written to the same effect.
- **Publishing and sharing**, by API or by hand.
- **`--pull`**, beyond reading the draft back: no edit was made in the UI to pull.
- **The dashboard after a new month lands.** Nothing in it depends on the dates, but
  it has only been queried with data through 2018-07.
- **Performance.** Three datasets return about 90,000 rows each for the dashboard to
  aggregate. That was instant as plain SQL; how the dashboard handles it was not seen.
