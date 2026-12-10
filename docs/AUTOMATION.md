# Automation: the scheduled job and CI

Until this phase every load and every build was started by hand, from one PC. Phase 6
adds two things that run without anyone typing a command:

- a **Databricks job** that, on a schedule, lands the next month of orders into bronze
  and rebuilds the published tables (`silver`, `gold`, `snapshots`);
- a **GitHub Actions workflow** that builds and tests the whole project on the
  warehouse for every pull request, in schemas of the pull request's own.

> **Status on 8 December 2026.** The job is deployed (schedule paused), `prod` is built,
> and 2018-07 was landed by a run of the job. The prod fact was then compared with a
> rebuild from scratch: 105,401 rows, 0 different. The warehouse half of CI has **not**
> run on GitHub, because the repository secrets are not set. The full list is under
> [What was run](#what-was-run-and-what-was-not).
>
> **Since then:** the pull request was merged and the job redeployed to follow `main`
> with its schedule on (read back from the workspace on the evening of 8 December).
> No scheduled run has happened yet; the first is due on Monday 14 December 2026.

## The pieces

| File | What it is |
|------|------------|
| [jobs/olist_pipeline.yml](../jobs/olist_pipeline.yml) | The job: tasks, schedule, parameters. The single place to change it |
| [scripts/deploy_job.py](../scripts/deploy_job.py) | Sends that file to the workspace (creates or updates the job), optionally starts a run |
| [jobs/dbt_profile/profiles.yml](../jobs/dbt_profile/profiles.yml) | The dbt profile the job uses: one target, `prod` |
| [ingestion/stage_upstream.py](../ingestion/stage_upstream.py) | Run once from the PC: uploads the held-back months to the `upstream` volume |
| [ingestion/land_next_month.py](../ingestion/land_next_month.py) | The job's first task: lands the next month, inside the workspace |
| [.github/workflows/ci.yml](../.github/workflows/ci.yml) | CI: parse and lint, then build on the warehouse |
| [.github/workflows/ci-cleanup.yml](../.github/workflows/ci-cleanup.yml) | Drops a pull request's schemas when it closes |

## The scheduled job

### What a job is

A Databricks **job** is a list of **tasks** with dependencies between them, something
that starts it (a **trigger**, here a schedule) and the compute it runs on. Each start
is a **run**. A run is green when every task succeeded; if a task fails, the tasks
that depend on it do not start and the run is red.

This job has two tasks:

```text
land_next_month  ──►  dbt_build
(Python file)         (dbt deps, dbt source freshness, dbt build --target prod)
```

1. **`land_next_month`** runs [ingestion/land_next_month.py](../ingestion/land_next_month.py)
   on serverless compute. It loads one month into bronze, or nothing if no month is
   left.
2. **`dbt_build`** is a *dbt task*, a task type Databricks provides: it installs dbt,
   checks the project out and runs a list of dbt commands on the SQL warehouse.
   - `dbt deps` installs `dbt_utils`, at the version `package-lock.yml` pins.
   - `dbt source freshness` records how old each bronze order table is. It is
     warn-only by design ([INCREMENTAL.md](INCREMENTAL.md#source-freshness)), so it
     informs and never fails the run.
   - `dbt build` runs the seed, the snapshots, every model and every test in DAG
     order. It is one command on purpose: the fact must never be built without the
     dimensions it reads ([INCREMENTAL.md](INCREMENTAL.md#when-a-full-refresh-is-needed)),
     and `dbt build` cannot get that order wrong.

The order is the one the Phase 5b notes asked for: land, freshness, build. `dbt_build`
depends on `land_next_month`, so a landing that fails stops the run before any model is
touched.

### Defined as code

The job is not clicked together in the UI. [jobs/olist_pipeline.yml](../jobs/olist_pipeline.yml)
holds its settings in the shape the
[Jobs API](https://docs.databricks.com/api/workspace/jobs/create) takes, and
[scripts/deploy_job.py](../scripts/deploy_job.py) sends them:

```powershell
. .\scripts\load-env.ps1
```

```powershell
python scripts\deploy_job.py
```

The script finds the job by its name. If it exists it is overwritten with the file's
settings (the API's `reset`, so nothing edited in the UI survives), otherwise it is
created. Three values are filled in at deploy time and never committed: the branch to
check out, the catalog (from `DATABRICKS_CATALOG`) and the warehouse id (looked up in
the workspace; Free Edition has exactly one warehouse).

**Why not a Databricks Asset Bundle.** A bundle (`databricks.yml`, deployed with
`databricks bundle deploy`) is the tool Databricks recommends for this, and the YAML
here is close to a bundle's job resource. It needs the Databricks CLI, a separate
program that is not installed on the PC this was built on, and installing software was
not something to do unasked. The Python SDK was already there (dbt-databricks installs
it), so the deploy script uses it. Moving to a bundle later means installing the CLI
and wrapping the same job settings in `resources:`; it is listed under
[Next steps](#next-steps).

### No secret in the job

Nothing in the job holds a token.

- **The code** comes from GitHub at the start of every run (`git_source`). The
  repository is public, so Databricks needs no git credential. Tested: a job with no
  credential configured checked the repository out.
- **The landing task** gets a Spark session that is already signed in as the job's
  owner, and volumes appear as folders under `/Volumes`. The script only calls
  `spark.sql` and copies files.
- **The dbt task** is handed three environment variables by Databricks: `DBT_HOST`,
  `DBT_ACCESS_TOKEN` (a token made for that run, as the job's owner) and
  `DBT_WAREHOUSE_ID`. Their names were read in a test run; their values were not
  printed. [jobs/dbt_profile/profiles.yml](../jobs/dbt_profile/profiles.yml) is built
  on them.

The job runs **as its owner**, the user whose token deployed it. It can do what that
user can do in the workspace; there is no separate service account on Free Edition.

**Why the job has its own dbt profile.** Left alone, the dbt task generates a profile
whose target is named `databricks_cluster` (observed). The project's
[generate_schema_name](../macros/generate_schema_name.sql) writes the bare `silver`,
`gold` and `snapshots` only for a target named `prod` and prefixes everything else: in
the test run the fact resolved to `ci_preflight_job_gold`. So the job needs a profile
with a target called `prod`. The root `profiles.yml` has one, but it reads
`DATABRICKS_HOST`, `DATABRICKS_HTTP_PATH` and `DATABRICKS_TOKEN`, and none of those
exists inside a job.

The profile is passed on each command (`--profiles-dir jobs/dbt_profile --target prod`)
and not through the task's `profiles_directory` setting. The API documents that
setting as allowed only when the task has no `warehouse_id`, and the task must keep
its `warehouse_id`: the three variables were seen on a task that had one. The same
documentation says a generated profile "can be overridden on a per-command basis by
using the `--profiles-dir` command line argument". The runs of 8 December confirmed
it: with both in place dbt built into `silver`, `gold` and `snapshots`.

### Landing inside the workspace

`load_bronze.py` cuts the monthly files out of a zip on the PC. A job cannot do that,
and Free Edition cannot download the dataset. So the months that have not landed are
uploaded once, ahead of time, into a second volume:

```text
PC (once)                         workspace, every run
archive.zip ──stage_upstream.py──► bronze.upstream ──land_next_month.py──► bronze.landing ──COPY INTO──► bronze tables
                                   (waiting)                               (delivered)
```

```powershell
python ingestion\stage_upstream.py --from 2018-07
```

`upstream` is the outbox of the pretend source system: files that exist and have not
been delivered. Staging loads nothing and starts no warehouse. It was run on
8 December: 15 files and a `manifest.json` for 2018-07 to 2018-10; a second run
uploaded nothing; `--from 2018-06` was refused because that month has landed.

The files are produced by the same functions as the local loader, so a month landed by
the job has the same file names and bytes as if `load_bronze.py` had landed it, and
the two cannot disagree later. The `COPY INTO` statement is also shared: one function,
`copy_into_statement` in [olist_common.py](../ingestion/olist_common.py), is used by
both.

**How the task decides what to land.** There is no stored "last month landed". On
every run the script reads the manifest (months, files, row counts) and counts, per
file, the rows bronze holds (`_source_file`). Then, in this order:

1. **Is bronze sound?** Every staged file that is already in bronze must have exactly
   the manifest's row count. If one does not, the run fails there: nothing is loaded,
   the build does not run, and every later run fails the same way until a person has
   resolved it ([BRONZE.md](BRONZE.md#redoing-a-table)). The script never tries to
   repair a bad file by loading it again.
2. **Which month?** The earliest staged month that still has a file missing from
   bronze.
3. **Is that month whole?** All of its files that still have to be loaded must be in
   the `upstream` volume with the manifest's size, checked before the first is loaded.
4. **Load**, in the order orders, items, payments, reviews. After each file the rows
   in bronze are counted again; at the first file that does not match, the script
   stops, and the remaining tables of the month are not loaded.

| Situation | What the next run does |
|-----------|------------------------|
| The last run failed after loading orders, before items | The month still has files missing: the **same** month is picked and finished. Nothing is skipped |
| A file was loaded with the wrong number of rows | Step 1 fails, on this run and on every later one. No further month lands on top of a bad one |
| The last run loaded the month and then `dbt build` failed | Every file of that month is in bronze, so the next month is picked. The build runs again and the fact catches up on both |
| A file is asked for twice | The script leaves a loaded file alone, and `COPY INTO` keeps its own list of loaded file paths per table and skips them. Nothing is loaded twice |
| No staged month is left | The task prints so and succeeds; the run only builds |
| The manifest is missing or unreadable | The task fails. A job that is asked to land must know what exists; to build only, use `land` = `none` |
| The month was landed from the PC with `load_bronze.py` | Its files are in bronze with the manifest's counts (both programs produce the same files), so the job treats it as landed and moves to the next month. Harmless, but do not do it while a run is in progress |

**One month per run.** The script lands at most one month each time it is started.
The job makes that "per run" by never retrying the landing task: `max_retries: 0`,
and `disable_auto_optimization: true`, which switches off the retry serverless
compute otherwise does by itself (seen on the job's first run: one failure, two
attempts). Without both, a failure that came after the month's last load would be
retried, the retry would find the month complete and land the next one inside the
same run.

Note the third row: after a failed build the next run lands another month. If you
want the build fixed first, start a run with `land` set to `none`.

The decision in steps 1 and 2 is a plain function of two dictionaries and has unit
tests ([test_land_next_month.py](../ingestion/test_land_next_month.py)), which CI runs.
Steps 3 and 4 only run inside a job.

**Checked on a scratch table**, before the job touched bronze: `COPY INTO` through
`spark.sql` on serverless works; it writes `_source_file` in the same form the
warehouse wrote into bronze (`dbfs:/Volumes/...`); all rows of one statement share one
`_ingested_at`; a file loaded by one run is skipped by a later run; and the
**warehouse** skips a file that job compute loaded (0 rows inserted). The list of
loaded files lives in the Delta table, not in the compute. The reverse direction (job
compute skipping a file the warehouse loaded) was not run.

**A trap met on the first run.** The script ended with `sys.exit(main())`, the usual
way to end a Python program. A Databricks Python task runs the file inside IPython,
where even `sys.exit(0)` surfaces as a `SystemExit` exception, and the task was marked
failed although it had printed "nothing landed" and done nothing wrong. The dbt task
was skipped (`UPSTREAM_FAILED`) and Databricks retried the landing task once by
itself, which is how the automatic retry came to light. The script now exits only
with a non-zero code and otherwise simply ends.

### Parameters: three ways to run

| `land` | Landing task | Use |
|--------|--------------|-----|
| `next` (default) | Lands the next month | The schedule |
| `plan` | Prints which month and files would land; changes nothing | Before the first real landing |
| `none` | Does nothing | Build only: the first prod build, or after fixing a failed build |

```powershell
python scripts\deploy_job.py --run plan
```

deploys, starts one run with that value, waits, and prints each task's last lines
(with ids blanked). Without `--branch` the job keeps the branch it has, so this is
safe to type at any time. In the UI the same is **Run now with different
parameters**.

### Schedule, concurrency, failures

- **Schedule: 09:00 UTC every Monday.** A newly created job starts **paused**;
  `deploy_job.py --unpause` switches the schedule on and `--pause` off. A deploy with
  neither flag leaves it as it is, so redeploying or using `--run` never changes it
  by accident. The branch and the failure e-mail are kept the same way.
- **The schedule only runs `main`.** The script refuses any deploy that would leave
  the schedule on while the job follows another branch. A feature branch is for runs
  started by hand.
- **A build elsewhere during the Monday run can read half a month.** Bronze is shared
  by every target. A CI build or a local `dbt build` that happens to run while the job
  is between two of its four loads sees orders without their items or payments. Its
  fact and `obt_orders` are still consistent with what it read, and
  `bronze__order_months_are_complete` warns (a warning, not a failure). Running it
  again after the job has finished gives the complete month. Weekly, not daily: three months are left to land, each run costs a
  few minutes of the warehouse, and Free Edition stops all compute for the day when
  its quota is used up.
- **`max_concurrent_runs: 1`, with queueing.** The incremental fact's high-water marks
  assume that two loads of the same bronze table never overlap
  ([INCREMENTAL.md](INCREMENTAL.md#what-counts-as-new-one-high-water-mark-per-source)).
  A run started while another is going waits. This covers the job only: do not run
  `load_bronze.py` from the PC while a run is in progress.
- **Timeout: one hour** for the whole run.
- **Seeing a failure.** A failed run is red in **Jobs & Pipelines**, with each task's
  output. For an e-mail, set `OLIST_NOTIFY_EMAIL` in your terminal before deploying;
  the address is stored in the job's settings in the workspace and not in the
  repository. Whether Free Edition sends job e-mails was not tested.
- **Freshness after the last month.** Once 2018-10 has landed nothing new arrives, and
  35 days later `dbt source freshness` warns on every run, for good. It is a warning
  and the run stays green. Pausing the schedule at that point is reasonable.

### When the months land

In order, one per successful scheduled run, from the first Monday after the schedule
is unpaused: 2018-08 (6,512 orders), then 2018-09 (16), then 2018-10 (4, no items).
2018-07 was landed by a manual run on 8 December
([first deployment](#first-deployment)). After 2018-10 the job only builds.

### Change batches stay manual

The job never applies a change batch (the simulated seller moves and product
re-categorisations). A batch needs a row in `seeds/change_batches.csv` giving its
effective date, which is a commit, and a job that edits the repository is a different
kind of job. To land one by hand:

1. Make sure no job run is in progress, and run a build so the snapshots hold the
   state before the change: `python scripts\deploy_job.py --run none`.
2. `python ingestion\simulate_changes.py --batch 3`
3. Add the row to `seeds/change_batches.csv`, dated the first day of the month after
   the latest landed month ([GOLD.md](GOLD.md#effective-dating)). Commit, open a pull
   request, merge.
4. Run the job again with `land` set to `none`, or let the next scheduled run pick it
   up.

Between steps 2 and 4 `change_batches__match_bronze_batches` fails on prod, because
bronze holds a batch the merged seed does not know. Keep that window short.

### First deployment

The order matters, because landing cannot be undone. On a copy of your own, with
bronze loaded through some month (`load_bronze.py --through 2018-05` in
[SETUP.md](SETUP.md)):

```powershell
python ingestion\stage_upstream.py --from 2018-06
```

```powershell
python scripts\deploy_job.py --run none
```

```powershell
python scripts\deploy_job.py --run plan
```

```powershell
python scripts\deploy_job.py --run next
```

```powershell
.\scripts\verify-incremental.ps1 -IncrementalSchema gold
```

1. Stage the months. **`--from` is the month right after your `--through`**
   (2018-06 after `--through 2018-05`). The job lands what is staged and knows
   nothing of a month that was never staged, so staging from a later month would
   leave the months in between out of bronze for good, with no error anywhere
   downstream. `stage_upstream.py` therefore refuses a `--from` whose preceding month
   is neither landed nor staged.
2. `--run none`: the first prod build, with nothing landed. It proves the dbt task,
   the profile and the `prod` schemas before anything irreversible. The fact is
   created in full; no `--full-refresh` is needed.
3. `--run plan`: must name the month you staged from, and its four files.
4. `--run next`: lands that month and builds. The fact's first incremental merge on
   prod.
5. The verify script rebuilds the fact from scratch in throwaway schemas and compares
   it with `gold.fct_order_items`, row by row. It must report 0 differences.

A new job follows `main` and is created with its schedule paused, so nothing lands
until you say so. When the runs above are green, start the schedule:

```powershell
python scripts\deploy_job.py --unpause
```

**As it was run here** (8 December, results under
[What was run](#what-was-run-and-what-was-not)): bronze held purchases through
2018-06, so staging was `--from 2018-07`, and because the job's files were not on
`main` before the pull request was merged, each `deploy_job.py` command also carried
`--branch phase-6-automation`. After the merge, `--branch main --unpause` moved the
job to `main` and started the schedule. The refusal of a gap in `stage_upstream.py`
was added later (Phase 7): its month arithmetic has unit tests, and the refusal
itself has not been triggered against a workspace.

## CI on pull requests

### What runs

[.github/workflows/ci.yml](../.github/workflows/ci.yml) has two jobs.

| Job (check name) | Needs | Does |
|------------------|-------|------|
| **Parse and lint** | Nothing | `dbt parse`, `sqlfluff lint`, compiles the Python scripts, runs the landing task's unit tests. Since Phase 7 also validates the dashboard's files, and since Phase 8a runs the agent's unit tests and checks the metrics catalog against the manifest ([AGENT.md](AGENT.md)). Same check name as since Phase 1 |
| **Build on warehouse** (new) | Three secrets and one variable | `dbt build --target ci` twice into `ci_pr<number>_silver`, `_gold`, `_snapshots`, then drops them |

**CI for data** differs from CI for application code in one way: the tests need the
data. A unit test runs on rows written in YAML, but the 367 data tests check the real
tables, so the pull request's models have to be built somewhere, from the real bronze,
without touching what anyone else uses. That is what the per-pull-request schema prefix
is for ([generate_schema_name](../macros/generate_schema_name.sql)): pull request 42
builds into `ci_pr42_*`, reads the shared bronze, and cannot write to `dev_*` or the
bare prod names.

**Why the build runs twice.** In empty schemas every table is created from scratch, so
the first run executes the fact's full-build branch and the snapshots' first-run path.
The second run finds the tables there: the fact takes its incremental branch and
merges (zero rows, bronze has not changed), and the snapshots compare against what
they stored. Without it, the code path the scheduled job uses every week would only be
covered by unit tests.

### Choices, and why

- **`pull_request`, never `pull_request_target`.** With `pull_request`, a run for a
  fork's pull request gets no secrets. `pull_request_target` runs with the secrets
  while building code a stranger wrote, which is how tokens get stolen.
- **Forks skip the warehouse job** (a job-level `if` comparing the head repository
  with this one). They still get Parse and lint.
- **A repository without the settings stays green; a half-configured one fails.**
  Secrets cannot be read in a job-level `if`, so the first step counts them. With none
  set the job passes with a warning annotation and builds nothing; that also covers
  Dependabot pull requests, which get no secrets. With one to three of the four set it
  fails, because that can only be a mistake. A green "Build on warehouse" therefore
  means "built and tested" only if the log shows the build steps ran.
- **Secrets reach only the steps that need them.** The host, HTTP path and token are
  in the `env` of the dbt steps, not of the whole job. The steps that run other
  people's code (the checkout and setup actions, `pip install`, `dbt deps`) never see
  them.
- **No cancelling of a running build, one build per pull request at a time.** A push
  made during a build waits for it, cleanup included. GitHub keeps one waiting run per
  group: of several pushes made meanwhile, only the newest runs afterwards. Cancelling
  half-way would let the new run build in schemas the old one is still dropping.
- **Cleanup three times over.** Leftover schemas are dropped before the build (so the
  first run really starts empty), after it under `if: always()` (so a red build leaves
  nothing), and when the pull request closes
  ([ci-cleanup.yml](../.github/workflows/ci-cleanup.yml), for runs that died before
  their own cleanup). The macro behind all three,
  [drop_ci_schemas](../macros/drop_ci_schemas.sql), refuses any target but `ci` and
  any prefix that is not `ci...` or `verify...`. One gap, not tested: GitHub does not
  start `pull_request` workflows for a pull request that has merge conflicts, so one
  closed in that state may keep its schemas. They are dropped by the next run that
  uses the same number (none will) or by hand:
  `$env:DBT_CI_SCHEMA='ci_pr<number>'; dbt run-operation drop_ci_schemas --target ci`.
- **Timeout 30 minutes.** Two builds took 288 and 242 seconds from the PC in the
  pre-flight.
- **Nothing is uploaded.** `logs/` and `target/` hold compiled SQL with the catalog
  name and, in the debug log, connection details. They stay on the runner.

### What the public log can show

The repository is public, so its Actions logs are too. Checked by running dbt locally
and searching its output for the real values:

| Case | Host | HTTP path or warehouse id | Token | Anything else |
|------|:----:|:-------------------------:|:-----:|---------------|
| Warehouse refuses to start | No | No | No | |
| Wrong HTTP path | No | No | No | **The numeric workspace id** |
| Wrong token | No | No | No | |

GitHub replaces the exact value of each secret with `***`. Two things fall outside
that, and the workflow handles both:

- a *part* of a secret printed alone (the warehouse id is the tail of the HTTP path,
  the workspace's name is the first label of the host): registered as extra masks with
  `::add-mask::`;
- the workspace id, which is in no secret: every dbt command is piped through `sed`,
  which blanks any run of 12 or more digits.

`dbt debug` prints the host and HTTP path by design and is never run in CI. The
catalog name is a repository *variable*, not a secret: it is not sensitive, and as a
secret GitHub would replace it with `***` in every log line that names a table.

A successful build's output was not searched the same way on GitHub itself, since the
warehouse job has not run there yet. Locally it names schemas, models and tests only.

### The secrets

Set by the repository owner under **Settings > Secrets and variables > Actions**
([SETUP.md](SETUP.md#10-add-the-github-actions-secrets)): three secrets,
`DATABRICKS_HOST`, `DATABRICKS_HTTP_PATH` and `DATABRICKS_TOKEN`, and one variable,
`DATABRICKS_CATALOG`. CI reaches the warehouse with a personal access token, because
it runs outside Databricks; the scheduled job, which runs inside, needs none.

### Slim CI: a next step, with its groundwork checked

Building everything twice for a one-line change is wasteful once a project is large.
**Slim CI** builds only what the pull request changed and what depends on it:

```text
dbt build --target ci --select state:modified+ --defer --state prod-state/
```

- `--state` points at a `manifest.json` of the reference version of the project. dbt
  compares the pull request's code with it; `state:modified+` selects the nodes that
  differ, plus everything downstream.
- `--defer` makes a `ref()` to a model that was *not* selected resolve to the table
  that manifest describes, the prod one, so the unchanged upstream models need not be
  rebuilt in the pull request's schemas.

It was not added. When CI was written prod did not exist yet, so the deferred build
could not be run; and it would replace the property the full build has today, that every pull request proves
the project builds from nothing; at 26 models and under ten minutes that is worth more
than the minutes saved.

The part that could be checked offline was: a manifest produced by
`dbt parse --target prod` and the same code selected with
`dbt ls --target ci --select state:modified+` gives **no nodes**. So the difference
between the targets (schema names, the prefix macro) does not make everything look
modified, which is the usual way this goes wrong. A sound version would produce the
reference manifest in the workflow itself, by checking out `main` and running
`dbt parse --target prod` (no warehouse, no stored artifact), then build
`state:modified+` with `--defer`. One caveat to carry over: prod is built from
whatever the job last ran, which can lag `main` by up to a week, so a model merged
since the last run does not exist in prod yet and a deferred `ref()` to it would fail.

## Costs and limits on Free Edition

- **Money: none.** There is no bill. The limit is a daily fair-use quota; when it is
  used up, compute stops until the next day. Databricks does not publish the number.
- **One warehouse, 2X-Small.** A CI build and a scheduled run at the same time share
  it and both slow down. Neither breaks: they write different schemas.
- **A run of the job** took about three and a half minutes on 8 December: 30 to 60
  seconds for the landing task (serverless job compute) and two and a half minutes for
  the dbt task, of which the build itself was 89 to 111 seconds. That is faster than
  the same build from the PC (four to five minutes), which pays a network round trip
  for each of its 406 nodes.
- **A pull request** costs two builds, about nine minutes of the warehouse.
- **At most five job tasks at once**; this job has two, one after the other.
- **GitHub Actions** is free for public repositories.

### Free Edition can switch compute off

It happened during this phase. On the morning of 8 December, four days after the
pre-flight (two builds of under five minutes each and one small job), the workspace
answered:

| Action | Answer |
|--------|--------|
| Start the SQL warehouse, or connect with dbt | `BAD_REQUEST: Cannot create the resource, please try again later.` |
| Submit a job run | `Triggering new runs for organization <id> is currently disabled temporarily.` |
| Create a job | `PermissionDenied: Organization <id> has been cancelled or is not active yet` |

Reading still worked (listing jobs, warehouses and files), and so did uploading files
to a volume. Some hours later everything worked again, with nothing changed on this
side. Databricks does not say what triggers it; the quota is the likely cause, and
the third message reads more alarming than it turned out to be.

What it means for the pipeline: a scheduled run that falls in such a window does not
start, or fails at once, and lands nothing. Nothing is lost, because the next run
picks the same month. In CI the build fails with the first message. In both cases the
fix is to wait and start it again.

## What was run, and what was not

**Run, pre-flight (4 December):**

| What | Result |
|------|--------|
| Token: list jobs, list workspace, create a job, run it, delete it | All allowed with the token in use |
| `dbt build --target ci` into empty `ci_preflight_*` schemas | 406 nodes, 405 pass, 1 no-op (the exposure), 0 warn, 0 skip, 288 s. Both snapshot agreement tests pass with snapshots starting empty; the 9 unit tests pass before the fact's table exists |
| The same build again | 405 pass, 1 no-op, 242 s. The fact ran incrementally |
| Throwaway job: dbt task from the public repository on serverless | `dbt deps`, compile and `ls` succeeded in 79 s with no stored credential |
| Throwaway notebook on serverless | Volume read and write, `COPY INTO` and its skip-already-loaded behaviour, as described above |
| dbt failure output searched for secrets | Table above |

**Run, deployment (8 December), all through `scripts/deploy_job.py`:**

| Step | Result |
|------|--------|
| `stage_upstream.py --from 2018-07` | 15 files staged; a repeat uploads 0; `--from 2018-06` refused |
| Deploy | Job created, schedule paused; later deploys updated it and left it paused |
| `--run none`, first attempt | **Failed**: the `sys.exit(0)` trap described above. Nothing landed, nothing built |
| `--run none`: the first prod build | Green in 3 min 19 s. dbt: 406 nodes, 405 pass, 1 no-op, 111 s. `silver`, `gold`, `snapshots` created; fact 98,309 rows |
| `--run plan` | Named 2018-07 and its four files, changed nothing. dbt: 405 pass, 98 s; the fact merged 0 rows |
| `--run next`: **2018-07 landed** | orders 6,292, items 7,092, payments 6,507, reviews 6,269, each equal to the manifest. dbt: 405 pass, 89 s; **the fact merged 7,092 inserted, 0 updated** |
| `verify-incremental.ps1 -IncrementalSchema gold` | **EQUAL: 105,401 rows in both, 0 different, 0 only in one side.** Exit code 0, 120 s |

**Run after the review of the pull request (8 December, later the same day):**

| Step | Result |
|------|--------|
| Redeploy without `--branch` | Job updated, branch and pause state kept. Read back from the workspace: `max_retries` 0, `retry_on_timeout` false, `disable_auto_optimization` true, `max_concurrent_runs` 1, schedule paused |
| `--run plan` with the new landing checks | Named **2018-08** (6,512 orders, 7,248 items, 6,698 payments, 6,487 reviews), changed nothing. dbt: 405 pass, 104 s |
| A run started with an invalid `land` value | The landing task failed once (**attempt 0 only, no retry**), the dbt task was skipped. The script rejects the value before touching Spark, so nothing could be loaded |
| `deploy_job.py --unpause` while the job follows the branch | Refused, nothing changed |
| `drop_ci_schemas` with `dry_run` on 16 prefixes | `ci`, `ci_pr42`, `ci_manual`, `verify`, `verify_2` and `CI_Upper` (as `ci_upper`) accepted; `dev`, `prod`, `default`, `gold`, `cidev`, `verifyx`, `ci-x`, `ci_`, `dev_ci`, `ci_pr42_` refused; target `dev` refused |
| `drop_ci_schemas` for real, prefix `ci_scratchtest`; `verify-incremental.ps1 -IncrementalSchema gold` | Both ran their drops. The verify script again: EQUAL, 105,401 rows, 0 different |
| Bronze row counts afterwards | Unchanged: 92,909 / 105,401 / 97,168 / 92,718. 2018-08 was not landed |

Prod after the landing:

| | |
|---|---|
| Bronze | orders 92,909; items 105,401; payments 97,168; reviews 92,718 |
| `gold.fct_order_items` | 105,401 rows; item prices 12,736,812.37; freight 2,103,265.94; allocated payments 14,842,882.60; 3 rows with no allocation; latest purchase 2018-07-31; **0 rows on the unknown member** |
| July in the fact | 7,092 items of 6,273 orders (19 of the month's 6,292 orders have no item) |
| `gold.obt_orders` | 92,909 |
| Dimensions | `dim_customer` 89,820; `dim_seller` 3,136; `dim_product` 33,012; `dim_date` 1,827 |
| Snapshots | `snap_sellers` 3,095; `snap_products` 32,951: one row per id, as expected of snapshots born after both change batches |
| First rows on the batch-2 versions (valid from 2018-07-01) | 26 items of moved sellers (2,865.06 BRL) and 5 items of re-categorised products (1,177.97 BRL) |

The Delta history of the prod fact is short and tells the story: version 0 is the
create (98,309 rows), versions 1 to 10 set its constraints, version 11 is the merge of
the plan run (0 rows), version 13 the merge of the landing (7,092).

Also run: the month-picking function on a made-up manifest;
`deploy_job.py --dry-run`; both workflows on GitHub for this pull request ("Parse and
lint" green; "Build on warehouse" passed with the missing-secrets warning and built
nothing, as designed); the leftover `ci_preflight_*` and scratch schemas dropped.

**Not run:**

- **The warehouse build in GitHub Actions.** The repository secrets are not set. With
  it: the cleanup-on-close workflow, the `::add-mask::` lines, and a search of a real
  Actions log for the host or ids.
- **A scheduled run.** All runs were started by hand; the schedule is paused until the
  pull request is merged, because the job would otherwise keep following this branch.
- **A landing that fails half-way, or loads a wrong count, on the job.** The decision
  logic has unit tests; no real run was broken to see it. Whether
  `disable_auto_optimization` really stops the automatic retry is reported under
  "Run" above.
- **The months 2018-08 to 2018-10**, including 2018-10 with no items file.
- **`load_bronze.py` loading through the warehouse** since `olist_common.py` was
  changed (the SQL connection now opens on first use, and the `COPY INTO` text moved
  into a function). Its `--dry-run` passes, the statement is byte-identical to the one
  the previous version builds, and the upload path ran during staging. Nothing was
  landed from the PC in this phase, on purpose.
- Job failure e-mails, and the job checking out `main` (it has only run this branch).
- `dev` has not been built since the landing: `dev_gold.fct_order_items` still holds
  98,309 rows and will catch up with 2018-07 on the next local `dbt build`.

## Next steps

- After merging: `python scripts\deploy_job.py --unpause`, so the job follows `main`
  and the schedule starts. Set the Actions secrets and read the first real CI build.
- Slim CI, as described above.
- A Databricks Asset Bundle in place of `deploy_job.py`, if the CLI is installed.
- Publishing the dbt docs site (for example to GitHub Pages) is possible and optional.
  It makes model SQL, column names and row counts public, so it is the owner's
  decision; [INCREMENTAL.md](INCREMENTAL.md#what-the-generated-files-contain) lists
  exactly what the files contain.
