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
name becomes the `DATABRICKS_CATALOG` variable in step 5.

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

## 4. Try to create a personal access token

Whether Free Edition allows personal access tokens is not stated in the documentation,
so this step is an experiment. Either outcome is fine.

- [ ] Click your username in the top bar, then **Settings**.
- [ ] Click **Developer**.
- [ ] Next to **Access tokens**, click **Manage**.
- [ ] Click **Generate new token**.
- [ ] Enter a name, for example `dbt-local`.
- [ ] Set a lifetime in days, for example 90.
- [ ] If asked for a scope type, choose **Other APIs** (not **BI Tools**) and add these
      three scopes:
      - `sql`: SQL warehouses and running statements. This is what dbt uses.
      - `files`: uploading and downloading files. Phase 2 uploads the CSVs to a volume.
      - `unity-catalog`: catalogs, schemas, tables and volumes.
- [ ] Click **Generate**, copy the token straight into your password manager, then
      click **Done**. It is shown only once.

About the scopes. A scope limits which Databricks APIs a token may call, so a leaked
token can do less damage. **BI Tools** is described only as "for tools that connect to
Databricks SQL warehouses such as Tableau or Power BI"; the docs do not list what it
includes, so it may refuse the Phase 2 file upload. The three scopes above are the
documented ones for what this project does, but the docs do not state which scopes dbt
itself needs, so treat them as a first attempt. If `dbt debug` (step 7) or the Phase 2
upload fails with a permission or scope error, generate a new token with full workspace
access instead (the `all-apis` scope; the docs describe it for the REST API but not how
the UI labels it, so look for an option that selects no scope restriction), and revoke
the old one. **Check and note** which scopes worked.

Two things to remember:

- Databricks automatically revokes tokens that have not been used for 90 days. If dbt
  suddenly cannot authenticate after a long break, generate a new token.
- The token's own lifetime also ends it. A new one takes a minute to make.

**Check and note:** did **Access tokens** exist, and was a token created?

If it did not work, skip the token. Locally you will use `--target dev_oauth`, which
opens a browser login instead (not yet confirmed on Free Edition either; you will find
out in step 7). CI would then stay at parse and lint, as the plan allows.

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
- [ ] Create the folder `data\raw\` in the repo root and extract the zip into it, so
      the CSV files sit directly inside `data\raw\`.
- [ ] Check that these nine files are there:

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
data itself. Phase 2 uploads these files from your machine to a Unity Catalog volume.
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

- [ ] If you have no token, run this instead and complete the browser login:

```powershell
dbt debug --target dev_oauth
```

"All checks passed!" means dbt found the project, read the profile and reached the
warehouse. **Check and note** the result. If it fails, copy the error text (never the
token) for the next session.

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

Do not add any GitHub Actions secrets yet. Phase 6 does that.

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
