# Automation: the scheduled job and CI

Until this phase every load and every build was started by hand, from one PC. Phase 6
adds two things that run without anyone typing a command:

- a **Databricks job** that, on a schedule, lands the next month of orders into bronze
  and rebuilds the published tables (`silver`, `gold`, `snapshots`);
- a **GitHub Actions workflow** that builds and tests the whole project on the
  warehouse for every pull request, in schemas of the pull request's own.

> **Status on 8 December 2026: written, partly run.** The pre-flight tests ran on
> 4 December and are reported under [What was run](#what-was-run-and-what-was-not).
> Then the workspace stopped accepting work: the warehouse would not start, new job
> runs were refused and a job could not be created
> ([the error messages](#the-workspace-stopped-accepting-work)). So the job in this
> page **has not been deployed or run**, `prod` **has not been built**, and 2018-07
> **has not landed**. Everything below that has not been run says so.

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
using the `--profiles-dir` command line argument". **This combination is the first
thing to prove when the job runs**: it is taken from the documentation, not from a run.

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
every run the script reads the manifest (months, files, row counts), reads from bronze
which files are already loaded (`_source_file`), and takes the **earliest staged month
that still has a file missing**. That makes a repeated run safe in both directions:

| Situation | What the next run does |
|-----------|------------------------|
| The last run failed after loading orders, before items | The month still has files missing: the **same** month is picked and finished. Nothing is skipped |
| The last run loaded the month and then `dbt build` failed | Every file of that month is in bronze, so the next month is picked. The build runs again and the fact catches up on both |
| A file is asked for twice | The script leaves a loaded file alone, and `COPY INTO` keeps its own list of loaded file paths per table and skips them. Nothing is loaded twice |
| No staged month is left | The task prints so and succeeds; the run only builds |

One month per run, always, tables in the order orders, items, payments, reviews. After
each file the script compares the rows in bronze with the manifest's count and fails
the run if they differ.

Note the second row: after a failed build the next run lands another month. If you
want the build fixed first, start a run with `land` set to `none`.

**Checked in the pre-flight**, on a scratch table: `COPY INTO` through `spark.sql` on
serverless works; it writes `_source_file` in the same form the warehouse wrote into
bronze (`dbfs:/Volumes/...`); all rows of one statement share one `_ingested_at`; a
file loaded by one run is skipped by a later run. **Not checked**: that the *warehouse*
skips a file loaded from job compute, and the reverse. The list of loaded files lives
in the Delta table, not in the compute, so it should; the check was next when the
workspace stopped.

### Parameters: three ways to run

| `land` | Landing task | Use |
|--------|--------------|-----|
| `next` (default) | Lands the next month | The schedule |
| `plan` | Prints which month and files would land; changes nothing | Before the first real landing |
| `none` | Does nothing | Build only: the first prod build, or after fixing a failed build |

```powershell
python scripts\deploy_job.py --run plan
```

deploys, starts one run with that value, waits, and prints each task's last lines. In
the UI the same is **Run now with different parameters**.

### Schedule, concurrency, failures

- **Schedule: 09:00 UTC every Monday.** A newly created job starts **paused**;
  `deploy_job.py --unpause` switches the schedule on and `--pause` off. A deploy with
  neither flag leaves it as it is, so redeploying or using `--run` never changes it
  by accident. The failure e-mail is kept the same way. Weekly, not daily: three months are left to land, each run costs a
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
2018-07 is meant to be landed first by a manual run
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

The order matters, because landing cannot be undone.

```powershell
python ingestion\stage_upstream.py --from 2018-07
```

```powershell
python scripts\deploy_job.py --branch phase-6-automation --run none
```

```powershell
python scripts\deploy_job.py --branch phase-6-automation --run plan
```

```powershell
python scripts\deploy_job.py --branch phase-6-automation --run next
```

```powershell
.\scripts\verify-incremental.ps1 -IncrementalSchema gold
```

1. Stage the months (done).
2. `--run none`: the first prod build, with nothing landed. It proves the dbt task,
   the profile and the `prod` schemas before anything irreversible. The fact is
   created in full; no `--full-refresh` is needed.
3. `--run plan`: must name 2018-07 and four files.
4. `--run next`: lands 2018-07 and builds. The fact's first incremental merge on prod.
5. The verify script rebuilds the fact from scratch in throwaway schemas and compares
   it with `gold.fct_order_items`, row by row. It must report 0 differences.

After the pull request is merged, deploy once more without `--branch` (the job then
follows `main`) and add `--unpause`.

## CI on pull requests

### What runs

[.github/workflows/ci.yml](../.github/workflows/ci.yml) has two jobs.

| Job (check name) | Needs | Does |
|------------------|-------|------|
| **Parse and lint** | Nothing | `dbt parse`, `sqlfluff lint`, compiles the Python scripts. Unchanged from Phase 1, name included |
| **Build on warehouse** (new) | The four secrets | `dbt build --target ci` twice into `ci_pr<number>_silver`, `_gold`, `_snapshots`, then drops them |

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
- **A repository without the secrets stays green.** Secrets cannot be read in a
  job-level `if`, so the first step checks them and every later step is conditional on
  it; when they are missing the job passes with a warning annotation. A green
  "Build on warehouse" therefore means "built and tested" only if the log shows the
  build steps ran. The same covers Dependabot pull requests, which get no secrets.
- **No cancelling, one build per pull request at a time.** A second push waits for
  the first run, cleanup included. Cancelling half-way would let the new run build in
  schemas the old one is still dropping.
- **Cleanup three times over.** Leftover schemas are dropped before the build (so the
  first run really starts empty), after it under `if: always()` (so a red build leaves
  nothing), and when the pull request closes
  ([ci-cleanup.yml](../.github/workflows/ci-cleanup.yml), for runs that died before
  their own cleanup). The macro behind all three,
  [drop_ci_schemas](../macros/drop_ci_schemas.sql), refuses any target but `ci`.
- **Timeout 30 minutes.** Two builds took 288 and 242 seconds in the pre-flight.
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

`dbt debug` prints the host and HTTP path by design and is never run in CI. With
`DATABRICKS_CATALOG` stored as a secret, the catalog name also shows as `***` in the
log; that is harmless, if odd to read.

A successful build's output was not searched the same way on GitHub itself, since the
warehouse job has not run there yet. Locally it names schemas, models and tests only.

### The secrets

Set by the repository owner under **Settings > Secrets and variables > Actions**
([SETUP.md](SETUP.md#10-add-the-github-actions-secrets)): `DATABRICKS_HOST`,
`DATABRICKS_HTTP_PATH`, `DATABRICKS_CATALOG`, `DATABRICKS_TOKEN`. CI reaches the
warehouse with a personal access token, because it runs outside Databricks; the
scheduled job, which runs inside, needs none.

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

It was not added, for two reasons. First, it cannot be run until prod exists. Second,
it would replace the property the full build has today, that every pull request proves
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
- **A scheduled run** is the landing task (serverless job compute) plus the dbt task
  (installing dbt, then the build; a full build took four to five minutes from the
  PC). The job has not been timed, because it has not run.
- **A pull request** costs two builds, about nine minutes of the warehouse.
- **At most five job tasks at once**; this job has two, one after the other.
- **GitHub Actions** is free for public repositories.

### The workspace stopped accepting work

On 8 December, four days after the pre-flight (two builds of under five minutes each and
one small job), the workspace answered:

| Action | Answer |
|--------|--------|
| Start the SQL warehouse | `BAD_REQUEST: Cannot create the resource, please try again later.` |
| Submit a job run | `Triggering new runs for organization <id> is currently disabled temporarily.` |
| Create a job | `PermissionDenied: Organization <id> has been cancelled or is not active yet` |

Reading still worked (listing jobs, warehouses and files), and so did uploading files
to a volume. The cause is not known from the outside: it may be the quota, or the
account's state. It is the reason this phase's deployment is unfinished, and a
reminder that a pipeline on a free tier can stop for reasons the repository cannot see.

## What was run, and what was not

**Run:**

| What | Result |
|------|--------|
| Token: list jobs, list workspace, create a job, run it, delete it | All allowed with the token in use |
| `dbt build --target ci` into empty `ci_preflight_*` schemas | 406 nodes, 405 pass, 1 no-op (the exposure), 0 warn, 0 skip, 288 s. Both snapshot agreement tests pass with snapshots starting empty; the 9 unit tests pass before the fact's table exists |
| The same build again | 405 pass, 1 no-op, 242 s. The fact ran incrementally |
| Throwaway job: dbt task from the public repository on serverless | `dbt deps`, compile and `ls` succeeded in 79 s with no stored credential |
| Throwaway notebook on serverless | Volume read and write, `COPY INTO` and its skip-already-loaded behaviour, as described above |
| `stage_upstream.py` | 15 files staged; repeat uploads 0; landed month refused |
| `land_next_month.py`: the month-picking function | Unit-checked on a made-up manifest, on the PC |
| `deploy_job.py --dry-run`; both workflows parsed as YAML; `dbt parse` on `ci`, `prod` and the job's profile | Pass. The job's profile resolves the fact to `gold` |
| dbt failure output searched for secrets | Table above |

**Not run:**

- The job itself: `deploy_job.py` beyond `--dry-run`, `land_next_month.py` on Spark,
  the dbt task with `--profiles-dir jobs/dbt_profile` next to a `warehouse_id`
  (including whether `DBT_HOST` is in the form dbt-databricks accepts), a
  `spark_python_task` from a git source.
- `load_bronze.py` loading through the warehouse since `olist_common.py` was changed
  (the SQL connection now opens on first use, and the `COPY INTO` text moved into a
  function). Its `--dry-run` passes and the statement was compared, byte for byte,
  with the one the previous version builds; the upload path ran during staging.
- **The first prod build, the 2018-07 landing, and the equality check on prod.**
- The warehouse job in GitHub Actions (the secrets were not set), the cleanup
  workflow, and the `::add-mask::` lines.
- `drop_ci_schemas` after the pre-flight: `ci_preflight_silver`, `ci_preflight_gold`,
  `ci_preflight_snapshots` and a scratch schema `preflight_scratch` are probably still
  in the catalog. To remove them once the warehouse starts:
  `$env:DBT_CI_SCHEMA='ci_preflight'; dbt run-operation drop_ci_schemas --target ci`,
  and `drop schema if exists workspace.preflight_scratch cascade` in the SQL editor.
- Job failure e-mails.

## Next steps

- Finish [the first deployment](#first-deployment) once the workspace accepts work.
- Slim CI, as described above.
- A Databricks Asset Bundle in place of `deploy_job.py`, if the CLI is installed.
- Publishing the dbt docs site (for example to GitHub Pages) is possible and optional.
  It makes model SQL, column names and row counts public, so it is the owner's
  decision; [INCREMENTAL.md](INCREMENTAL.md#what-the-generated-files-contain) lists
  exactly what the files contain.
