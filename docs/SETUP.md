# Setup checklist (Phase 0)

The one-time steps only you can do, because they need your accounts. Work through them
in order; each later phase assumes they are done. Nothing here costs money.

Click paths were checked against the Databricks and dbt documentation in November 2026
(links under each step). Databricks does not document everything about Free Edition, so
a few steps say **"check and note"**: write what you find in the
[results table](#what-to-report-back) at the end.

Never paste a token into a chat, a screenshot or any file git tracks. The only file it
may go in is `.env`, which git ignores.

## Before you start

- [ ] **Python 3.11** is installed: `py -3.11 --version` prints a 3.11 version.
- [ ] **Git** is installed: `git --version` prints a version.
- [ ] **PowerShell may run local scripts.** Activating the virtual environment and
      loading `.env` both run a `.ps1` file. Check with `Get-ExecutionPolicy`. If it
      prints `Restricted` or `AllSigned`, allow local scripts for your user only:

```powershell
Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned
```

- [ ] **Long paths.** dbt packages and Python libraries create deeply nested folders,
      and Windows limits paths to 260 characters by default. Keeping the repository in
      a short path such as `D:\code\olist` avoids the problem. If you still see
      "Filename too long" or "path not found" errors, tell git to allow long paths:

```powershell
git config --global core.longpaths true
```

---

## 1. Create the Databricks Free Edition account

- [ ] Open the sign-up page: <https://login.databricks.com/?dbx_source=docs&intent=CE_SIGN_UP>
      (or the "Sign up for Free Edition" button on
      <https://www.databricks.com/learn/free-edition>).
- [ ] Choose a sign-up method: email (one-time code), Google or Microsoft. Use a
      personal account, not a work one.
- [ ] Wait for Databricks to create your workspace. You land on its home page.
- [ ] Copy the workspace URL from the address bar and keep it handy.

Why: Free Edition gives you one workspace with Unity Catalog (the catalog > schema >
table hierarchy dbt will write to) and one small serverless SQL warehouse (the compute
dbt will send SQL to). It is for non-commercial use, and a fair-use quota applies: if
you exceed it, compute pauses until the next day.

Docs: [Free Edition](https://docs.databricks.com/aws/en/getting-started/free-edition),
[limitations](https://docs.databricks.com/aws/en/getting-started/free-edition-limitations).

## 2. Note the catalog name

- [ ] In the left sidebar, click **Catalog**.
- [ ] Look at the catalogs listed. One was created with your workspace; the docs call
      it "the workspace catalog" and do not give a fixed name. **Check and note** its
      exact name.
- [ ] Optional, to learn whether Free Edition lets you create your own: click
      **Create catalog**, name it `olist`, select **Use default storage**, click
      **Create**. **Check and note** whether it worked.

Use `olist` as your catalog if it was created, otherwise the workspace catalog. This
name becomes the `DATABRICKS_CATALOG` variable in step 5. On the workspace this project
was built in, the workspace catalog is named `workspace`, and that is the one used.

Docs: [default storage](https://docs.databricks.com/aws/en/storage/default-storage).

## 3. Find the SQL warehouse connection details

- [ ] In the sidebar, under **SQL**, click **SQL Warehouses**.
- [ ] Click the name of the warehouse that is already there. Free Edition allows only
      one, capped at 2X-Small. **Check and note** its name.
- [ ] Open the **Connection details** tab.
- [ ] Copy **Server hostname**. It has no `https://` in front; keep it that way.
- [ ] Copy **HTTP path**.

Why: these two values are the address dbt connects to. The hostname identifies your
workspace, and the HTTP path identifies the warehouse inside it.

Docs: [compute connection details](https://docs.databricks.com/aws/en/integrations/compute-details).

## 4. Create a personal access token

Free Edition does allow personal access tokens (confirmed while building this project),
and the token is the path that works: everything in this repository, dbt and the bronze
loader alike, authenticates with it.

- [ ] Click your username in the top bar, then **Settings**.
- [ ] Click **Developer**.
- [ ] Next to **Access tokens**, click **Manage**.
- [ ] Click **Generate new token**.
- [ ] Enter a name, for example `dbt-local`.
- [ ] Set a lifetime in days, for example 90.
- [ ] If asked for a scope type, choose **Other APIs** (not **BI Tools**) and add these
      three scopes, each at its **read and write** level:
      - `sql` at **Read + Restricted query + Write**: SQL warehouses and running
        statements. dbt and the loader create schemas, tables and views with it.
      - `files` at **Read + Write**: uploading files. The loader uploads the CSVs to a
        volume.
      - `unity-catalog` at **Read + Write**: catalogs, schemas, tables and volumes.
- [ ] Click **Generate**, copy the token straight into your password manager, then
      click **Done**. It is shown only once.

About the scopes. A scope limits which Databricks APIs a token may call, so a leaked
token can do less damage. Each scope also has an access level, and **the level matters
as much as the scope**. The first token made for this project had the three scopes at
their read-only levels. `dbt debug` passed with it, because that command only runs a
`select`, and then every write failed:

| What was tried | Error returned |
|----------------|----------------|
| `create schema`, `create table` on the warehouse | `[OP_NOT_SUPPORTED_READ_ONLY] ... is not supported in read-only session mode` |
| Uploading a file to a volume | `Provided access token has scope(s) [files:read] that cannot send a PUT request to this endpoint` |
| Creating a schema through the Unity Catalog API | `Provided access token has scope(s) [unity-catalog:read] that cannot send a POST request to this endpoint` |

So a passing `dbt debug` proves the token can read, not that it can build. If you see
one of these errors, generate a new token with the write levels above, or with no scope
restriction at all (full workspace access), put it in `.env`, and revoke the old one.
The level names above are taken from the Databricks documentation
([scope modifiers](https://docs.databricks.com/aws/en/dev-tools/auth/scope-modifiers));
the labels in your workspace may differ slightly. The docs do not say which scopes the
**BI Tools** type selects, so avoid it.

Two things to remember:

- Databricks automatically revokes tokens that have not been used for 90 days. If dbt
  suddenly cannot authenticate after a long break, generate a new token.
- The token's own lifetime also ends it. A new one takes a minute to make.

**Check and note:** did **Access tokens** exist, and was a token created?

There is a `dev_oauth` target in `profiles.yml` that opens a browser login instead of
using a token. It did **not** work in this project's setup, so do not rely on it. It
also only covers dbt: the bronze loader needs the token.

Why: dbt runs outside Databricks, so it has to prove who it is. A token is a password
for programs: dbt sends it with every request, and you can revoke it without touching
your own login.

Docs: [personal access tokens](https://docs.databricks.com/aws/en/dev-tools/auth/pat),
[API scopes](https://docs.databricks.com/api/workspace/api/scopes),
[dbt-databricks connection setup](https://docs.getdbt.com/docs/core/connect-data-platform/databricks-setup).

## 5. Set the local environment variables (PowerShell)

`profiles.yml` holds no values; it reads four environment variables. Pick one way to
set them.

**Option A: a `.env` file, loaded per terminal (recommended).**

- [ ] In the repo root, copy the template: `Copy-Item .env.example .env`
- [ ] Open `.env` and fill in the four values from steps 2 to 4. Git ignores this file.
- [ ] In every new terminal, before using dbt, load it:

```powershell
. .\scripts\load-env.ps1
```

A trailing comment needs a space before the `#`. Put a value in double quotes if it
contains a `#` or spaces.

**Option B: store them in your Windows user profile, once.**

Run each line with your own value in place of the angle brackets, then open a new
terminal.

```powershell
[Environment]::SetEnvironmentVariable('DATABRICKS_HOST', '<server hostname>', 'User')
[Environment]::SetEnvironmentVariable('DATABRICKS_HTTP_PATH', '<http path>', 'User')
[Environment]::SetEnvironmentVariable('DATABRICKS_CATALOG', '<catalog name>', 'User')
```

Leave the token out of Option B. A user-level variable is written to the Windows
registry in plain text, stays there after you close the terminal, and is handed to
every program you start. It would also put the token in your PowerShell history. Keep
the token in `.env` and load it per terminal as in Option A; the two options combine,
since the loader only sets the names it finds in `.env`.

Why: keeping credentials in the environment, not in files git tracks, is what makes it
safe for this repository to be public. dbt does not read `.env` files by itself, which
is why Option A needs the loader script.

## 6. Download the Olist dataset

- [ ] Sign in to Kaggle (a free account is required to download).
- [ ] Open <https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce> and click
      **Download**. You get one zip of about 45 MB.
- [ ] Create the folder `data\raw\` in the repo root and put the zip in it as
      `data\raw\archive.zip`. There is no need to extract it: the loader reads the
      CSVs straight from the zip.
- [ ] The zip holds these nine files:

| File | Approx. size |
|------|--------------|
| `olist_customers_dataset.csv` | 9 MB |
| `olist_geolocation_dataset.csv` | 61 MB |
| `olist_order_items_dataset.csv` | 15 MB |
| `olist_order_payments_dataset.csv` | 6 MB |
| `olist_order_reviews_dataset.csv` | 15 MB |
| `olist_orders_dataset.csv` | 18 MB |
| `olist_products_dataset.csv` | 2 MB |
| `olist_sellers_dataset.csv` | 0.2 MB |
| `product_category_name_translation.csv` | 3 KB |

Why: Free Edition restricts outbound internet access, so Databricks cannot fetch the
data itself. The loader (step 9) uploads these files from your machine to a Unity
Catalog volume.
`data/` is git-ignored: the dataset is licensed CC BY-NC-SA 4.0 and does not belong in
the repository.

## 7. Check the connection

- [ ] Create and fill the virtual environment, if it is not there yet:

```powershell
py -3.11 -m venv .venv
```

```powershell
.\.venv\Scripts\Activate.ps1
```

```powershell
pip install -r requirements.txt
```

If `Activate.ps1` is refused, see the execution-policy note under
[Before you start](#before-you-start).

- [ ] Load the environment variables (step 5), then install the dbt packages. This
      downloads `dbt_utils` into `dbt_packages/` and needs no warehouse:

```powershell
dbt deps
```

- [ ] Test the connection:

```powershell
dbt debug
```

"All checks passed!" means dbt found the project, read the profile and reached the
warehouse. It does not prove the token may write; step 9 does. **Check and note** the
result. If it fails, copy the error text (never the token) for the next session.

## 8. Create the GitHub repository and add the remote

- [ ] Check which email your commits carry, since a public repository shows it:

```powershell
git config user.email
```

The commits already in this repository were made with that address. If you are happy
for it to be public, skip to the next checkbox.

To keep it private, turn on **Keep my email addresses private** under GitHub
**Settings > Emails**, copy the `...@users.noreply.github.com` address shown there, and
before the first push run these two commands in the repo root. The first sets the
address for this repository only; the second re-stamps every existing commit with it
(contents and messages stay the same, commit hashes change, which is harmless because
nothing has been pushed yet).

```powershell
git config user.email "<your noreply address>"
```

```powershell
git rebase --root --exec "git commit --amend --reset-author --no-edit"
```

Check the result with `git log --format="%h %ae %s"`.

Two things the rewrite does not do:

- Each commit message ends with a `Co-Authored-By:` line naming the AI assistant that
  wrote the code. It is part of the message, so the rewrite keeps it, and GitHub shows
  it as a co-author. Leave it or remove it as you prefer; it holds no address of yours.
- It only fixes commits that exist now. The first command above set the address for
  this repository, so later commits made here use it too. If you clone the repository
  again somewhere else, run that `git config user.email` command in the new clone
  before committing.

- [ ] Go to <https://github.com/new>.
- [ ] Give it a name (for example `olist-lakehouse`), set it to **Public**, and leave
      **Add a README**, **.gitignore** and **license** all off. The repository must be
      empty, because the local one already has commits.
- [ ] Click **Create repository**.
- [ ] Back in the repo root, connect and push, replacing the placeholders:

```powershell
git remote add origin https://github.com/<your-username>/<repo-name>.git
```

```powershell
git push -u origin main
```

The GitHub Actions secrets come last, in [step 10](#10-add-the-github-actions-secrets).

## 9. Load the bronze tables

- [ ] With the environment variables loaded (step 5), run the loader from the repo root:

```powershell
python ingestion\load_bronze.py --through 2018-05
```

- [ ] Then apply the two batches of simulated seller and product changes:

```powershell
python ingestion\simulate_changes.py --batch 1
```

```powershell
python ingestion\simulate_changes.py --batch 2
```

They are not optional. The project's seed of effective dates
(`seeds/change_batches.csv`) lists batches 1 and 2, and a test that fails the build
checks that bronze and the seed hold the same batches, so `dbt build` on a workspace
without them stops at that test.

The loader creates the `bronze` schema and a landing volume, uploads the CSVs, loads them into
Delta tables and checks the row counts. This is the first step that writes to the
workspace, so it is also the real test of the token's scopes (step 4).
[BRONZE.md](BRONZE.md) explains what it does, why the orders arrive in monthly slices,
and how to land the remaining months later.

## 10. Add the GitHub Actions secrets

CI builds every pull request on your warehouse ([AUTOMATION.md](AUTOMATION.md#ci-on-pull-requests)),
and for that GitHub needs the same four values as your `.env`: three as **secrets**
and the catalog name, which is not sensitive, as a **variable**.

- [ ] In the repository on GitHub: **Settings > Secrets and variables > Actions**.
      On the **Secrets** tab, **New repository secret**, three times:

| Secret | Value |
|--------|-------|
| `DATABRICKS_HOST` | Server hostname, no `https://` (step 3) |
| `DATABRICKS_HTTP_PATH` | HTTP path (step 3) |
| `DATABRICKS_TOKEN` | A personal access token (step 4) |

- [ ] On the **Variables** tab, **New repository variable**: `DATABRICKS_CATALOG`, with
      the catalog name (step 2), for example `workspace`.

The same from a terminal, with the GitHub CLI. Each `gh secret set` asks for the value
and does not show it; nothing is written to your shell history:

```powershell
gh secret set DATABRICKS_HOST
```

```powershell
gh secret set DATABRICKS_HTTP_PATH
```

```powershell
gh secret set DATABRICKS_TOKEN
```

```powershell
gh variable set DATABRICKS_CATALOG --body workspace
```

Set all four. With none, the warehouse job is skipped with a warning; with only some,
it fails and says how many it found.

- [ ] Prefer a **second token** made only for CI (name it `github-actions`), so that
      it can be revoked without breaking local work. It needs the `sql` scope at its
      write level and nothing else: CI only runs SQL.
- [ ] Open or update a pull request and check that the **Build on warehouse** job ran
      its build steps. Until the settings exist that job passes with a warning and
      builds nothing.

A secret can be replaced but never read back, by you or by anyone else. GitHub hides
its value in logs, and pull requests from forks do not receive it.

Why: GitHub Actions runs outside Databricks, so, like dbt on your PC, it has to
present a token. The scheduled job runs inside Databricks and needs none.

That the `sql` scope alone is enough for CI is taken from what CI does (it runs SQL
statements and calls no other API); it was not tested with such a token.

## 11. Deploy the scheduled job

- [ ] Follow [AUTOMATION.md](AUTOMATION.md#first-deployment). It uses the token in
      `.env` to call the Jobs API from your PC.

About the token: creating, running and deleting a job, and importing a notebook, all
worked with the token this project was built with. Which scopes that token carries
cannot be read back through the API, so this guide cannot name the exact scope to
add to a restricted token. If `deploy_job.py` is refused, the error message names the
missing scope: generate a new token that includes it (step 4), or one with no scope
restriction.

## 12. Deploy the dashboard

- [ ] After the job's first run has built `gold`, run
      `python scripts\deploy_dashboard.py`. It creates the dashboard as a draft in
      your home folder, from the files in `dashboards/`.
- [ ] Open **Dashboards** in the workspace and look at it.
      [DASHBOARD.md](DASHBOARD.md#draft-published-shared) explains publishing and
      sharing, which the script never does.

Listing, creating, updating and trashing a dashboard worked with the same token.

## 13. Optional: an OpenAI API key for the agent

Only the agent ([AGENT.md](AGENT.md)) needs this. The pipeline, the tests and the
dashboard run the same without it. Unlike everything above, **it costs money**: each
question is a few requests to a paid API.

- [ ] Create an API key in your OpenAI account, in a project with a low spending
      limit. The click path is not described here: it was not walked through when
      this was written.
- [ ] In `.env`, fill in `OPENAI_API_KEY=` (the name is already in `.env.example`).
      Never put the key anywhere else.
- [ ] If your virtual environment was created before the agent existed, install the
      packages again: `pip install -r requirements.txt` adds `openai`.
- [ ] Load the variables (`. .\scripts\load-env.ps1`), make sure dbt has written its
      manifest once (`dbt parse`), and ask something:

```powershell
python -m agent "What was the revenue of 2017?"
```

Optional variables, both explained in [AGENT.md](AGENT.md): `OPENAI_MODEL` picks
another model, and `DATABRICKS_AGENT_TOKEN` gives the agent a Databricks token of its
own that can only read.

Why a key in the environment and nowhere else: the same reason as the Databricks
token. The repository is public, and a key in a tracked file is a key published.

---

## What to report back

| Question | Your answer |
|----------|-------------|
| Exact name of the workspace catalog (step 2) | |
| Could you create a catalog named `olist`? (step 2) | |
| Name of the SQL warehouse (step 3) | |
| Did **Settings > Developer > Access tokens** exist? (step 4) | |
| Was a token created, and with which scope type? (step 4) | |
| Result of `dbt debug` (step 7), and with which target | |
| GitHub repository URL (step 8) | |

Do not write the token, the hostname or the HTTP path in this table.
