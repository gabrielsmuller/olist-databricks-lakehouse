"""Create or update the AI/BI dashboard from dashboards/olist_sales.lvdash.json.

    . .\\scripts\\load-env.ps1
    python scripts\\deploy_dashboard.py            # create or update the draft, then compare
    python scripts\\deploy_dashboard.py --check    # compare the workspace draft with the repo
    python scripts\\deploy_dashboard.py --sync     # copy the .sql files into the JSON, offline
    python scripts\\deploy_dashboard.py --pull     # bring edits made in the UI back into the repo
    python scripts\\deploy_dashboard.py --dry-run  # read and validate the files, connect to nothing

A dashboard is two things in one JSON file: DATASETS (SQL queries) and PAGES
of widgets that draw the datasets' columns. "Deploy" is one API call that
sends that file to the workspace as the dashboard's DRAFT. It runs no query:
the queries run on the SQL warehouse when someone opens the dashboard.

The script is safe to repeat. It looks for a dashboard with the name below:
if there is one, its draft is overwritten with the file (edits made in the UI
since the last deploy are lost; use --pull first to keep them), otherwise it
is created in your home folder. It refuses to guess if two dashboards have
the name. It never publishes and never changes who can see the dashboard:
those stay decisions made in the UI (docs/DASHBOARD.md says which clicks).

THE QUERIES LIVE TWICE, AND THE SCRIPT KEEPS THEM EQUAL. The JSON holds each
dataset's SQL as a list of lines, which is unpleasant to read and to review.
So every dataset also has a file, dashboards/queries/<dataset name>.sql, and
that file is the one to edit. --sync writes the .sql files into the JSON; a
deploy refuses to run while the two differ, so what is reviewed in a pull
request is what reaches the workspace.

The queries name tables as `gold.<table>`, with no catalog. The catalog comes
from DATABRICKS_CATALOG and is given to the API as the datasets' default
catalog, so no catalog name is fixed in the file.

Credentials come from the same environment variables as everything else
(DATABRICKS_HOST, DATABRICKS_TOKEN, DATABRICKS_CATALOG). Nothing that
identifies the workspace is printed: not the host, not the dashboard's id or
URL, not its folder (which contains the owner's user name).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DASHBOARD_FILE = REPO / "dashboards" / "olist_sales.lvdash.json"
QUERY_DIR = REPO / "dashboards" / "queries"

# The dashboard's name in the workspace. The script finds the dashboard by
# this name, so renaming it here creates a second dashboard.
DISPLAY_NAME = "Olist: sales, delivery and reviews"

# Every query must read these and nothing else: gold is the published layer,
# and a dashboard on silver or bronze would bypass the tests that guard gold.
ALLOWED_SCHEMA = "gold"

_hidden: list[str] = []


def require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        sys.exit(f"Environment variable {name} is not set. "
                 "Load them first with:  . .\\scripts\\load-env.ps1")
    return value


def mask(text: str) -> str:
    """Hide what identifies the workspace in text that is about to be printed.

    Error messages come from Databricks and can name the host, the user's
    folder, or carry ids. Dashboard ids are 32 hexadecimal characters, so the
    digits-only rule of deploy_job.py would not catch them.
    """
    for secret in _hidden:
        text = text.replace(secret, "<hidden>")
    return re.sub(r"[0-9a-f]{16,}|[0-9]{9,}", "<id>", text)


def safe_error(error: Exception) -> str:
    """Error text without the workspace details the SDK appends to messages."""
    text = re.split(r"\.?\s*Config:", str(error), maxsplit=1)[0]
    return f"{type(error).__name__}: {mask(text).strip()[:600]}"


def query_lines(sql: str) -> list[str]:
    """SQL text as the JSON stores it: one string per line, newline kept."""
    return sql.splitlines(keepends=True)


def load_definition(sync: bool = False) -> dict:
    """Read the JSON and check it against the .sql files (or, with sync, fix it)."""
    definition = json.loads(DASHBOARD_FILE.read_text(encoding="utf-8"))
    names = [dataset["name"] for dataset in definition.get("datasets", [])]
    on_disk = sorted(path.stem for path in QUERY_DIR.glob("*.sql"))
    if sorted(names) != on_disk:
        sys.exit(f"The datasets in {DASHBOARD_FILE.name} are {sorted(names)} but "
                 f"dashboards/queries/ holds {on_disk}. One .sql file per dataset, same name.")

    different = []
    for dataset in definition["datasets"]:
        sql = (QUERY_DIR / f"{dataset['name']}.sql").read_text(encoding="utf-8")
        # Comments may mention other layers; only the SQL itself is checked.
        code = re.sub(r"--[^\n]*", "", sql)
        tables = re.findall(r"\b(?:from|join)\s+([A-Za-z_][\w.]*)", code, flags=re.IGNORECASE)
        ctes = set(re.findall(r"\b(\w+)\s+as\s*\(", code, flags=re.IGNORECASE))
        wrong = [table for table in tables
                 if table not in ctes and not re.fullmatch(rf"{ALLOWED_SCHEMA}\.\w+", table)]
        if wrong:
            sys.exit(f"{dataset['name']}.sql reads {sorted(set(wrong))}. Dashboard queries read "
                     f"`{ALLOWED_SCHEMA}.<table>` only, written without a catalog.")
        if dataset.get("queryLines") != query_lines(sql):
            different.append(dataset["name"])
            dataset["queryLines"] = query_lines(sql)

    if different and sync:
        write_definition(definition)
        print(f"Synced into {DASHBOARD_FILE.name}: {', '.join(different)}.")
    elif different:
        sys.exit(f"{DASHBOARD_FILE.name} and the .sql files differ for: {', '.join(different)}. "
                 "Run  python scripts\\deploy_dashboard.py --sync  and commit the result.")
    elif sync:
        print("Nothing to sync: the JSON already holds the .sql files.")

    # Every widget must draw a dataset that exists.
    for page in definition.get("pages", []):
        for item in page.get("layout", []):
            for query in item["widget"].get("queries", []):
                if query["query"]["datasetName"] not in names:
                    sys.exit(f"Widget {item['widget']['name']!r} reads dataset "
                             f"{query['query']['datasetName']!r}, which is not defined.")
    return definition


def write_definition(definition: dict) -> None:
    DASHBOARD_FILE.write_text(json.dumps(definition, indent=2, ensure_ascii=False) + "\n",
                              encoding="utf-8", newline="\n")


def comparable(definition: dict) -> dict:
    """A definition without what the workspace adds on its own.

    The API stores the default catalog and schema on each dataset. They come
    from the environment at deploy time and are not part of the file.
    """
    copy = json.loads(json.dumps(definition))
    for dataset in copy.get("datasets", []):
        dataset.pop("catalog", None)
        dataset.pop("schema", None)
    return copy


def summary(definition: dict) -> str:
    pages = definition.get("pages", [])
    widgets = sum(len(page.get("layout", [])) for page in pages)
    return (f"{len(definition.get('datasets', []))} datasets, {len(pages)} pages, "
            f"{widgets} widgets")


def main() -> int:
    parser = argparse.ArgumentParser(description="Create or update the AI/BI dashboard draft.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true",
                      help="Compare the workspace draft with the repository; change nothing.")
    mode.add_argument("--sync", action="store_true",
                      help="Write dashboards/queries/*.sql into the JSON; connect to nothing.")
    mode.add_argument("--pull", action="store_true",
                      help="Overwrite the JSON and the .sql files with the workspace draft.")
    mode.add_argument("--dry-run", action="store_true",
                      help="Read and validate the files; connect to nothing.")
    args = parser.parse_args()

    if args.sync:
        load_definition(sync=True)
        return 0
    if args.dry_run:
        print(f"{DASHBOARD_FILE.name}: {summary(load_definition())}. Dry run: nothing sent.")
        return 0

    host = require_env("DATABRICKS_HOST")
    token = require_env("DATABRICKS_TOKEN")
    catalog = require_env("DATABRICKS_CATALOG")
    _hidden.append(host)

    from databricks.sdk import WorkspaceClient
    from databricks.sdk.errors import NotFound
    from databricks.sdk.service.dashboards import Dashboard

    try:
        workspace = WorkspaceClient(host=f"https://{host}", token=token, auth_type="pat")
        # The dashboard's folder is /Users/<user name>, and the user name is
        # an e-mail address: keep it out of anything printed.
        _hidden.append(workspace.current_user.me().user_name or "\0")

        # list() leaves out dashboards that are in the trash.
        matches = [d for d in workspace.lakeview.list() if d.display_name == DISPLAY_NAME]
        if len(matches) > 1:
            sys.exit(f"{len(matches)} dashboards are named {DISPLAY_NAME!r}. Move the extras "
                     "to the trash in the UI, then run this again.")
        current = workspace.lakeview.get(matches[0].dashboard_id) if matches else None

        if args.pull:
            if not current:
                sys.exit(f"No dashboard named {DISPLAY_NAME!r} in the workspace.")
            definition = comparable(json.loads(current.serialized_dashboard))
            for dataset in definition.get("datasets", []):
                (QUERY_DIR / f"{dataset['name']}.sql").write_text(
                    "".join(dataset.get("queryLines", [])), encoding="utf-8", newline="\n")
            write_definition(definition)
            print(f"Pulled the workspace draft into the repository: {summary(definition)}. "
                  "Read the diff before committing; a dataset deleted in the UI leaves its "
                  ".sql file behind.")
            return 0

        definition = load_definition()

        if not args.check:
            # Free Edition has exactly one SQL warehouse. Looking its id up
            # here keeps the id out of the repository.
            warehouses = list(workspace.warehouses.list())
            if len(warehouses) != 1:
                sys.exit(f"Expected exactly one SQL warehouse, found {len(warehouses)}.")
            body = Dashboard(display_name=DISPLAY_NAME,
                             serialized_dashboard=json.dumps(definition),
                             warehouse_id=warehouses[0].id)
            if current:
                # The etag makes the update fail, instead of overwriting, if
                # someone saved the dashboard between the read above and now.
                body.etag = current.etag
                current = workspace.lakeview.update(current.dashboard_id, body,
                                                    dataset_catalog=catalog)
                print(f"Updated the draft of {DISPLAY_NAME!r}: {summary(definition)}.")
            else:
                current = workspace.lakeview.create(body, dataset_catalog=catalog)
                print(f"Created {DISPLAY_NAME!r} as a draft in your home folder: "
                      f"{summary(definition)}.")
            current = workspace.lakeview.get(current.dashboard_id)
        elif not current:
            sys.exit(f"No dashboard named {DISPLAY_NAME!r} in the workspace. Deploy it first.")

        # Read back what the workspace stored and compare it with the file.
        stored = comparable(json.loads(current.serialized_dashboard))
        if stored != comparable(definition):
            print("DIFFERENT: the workspace draft is not what the repository holds. Either it "
                  "was edited in the UI (keep the edits with --pull, or deploy to discard "
                  "them), or the workspace rewrote part of the file on saving.", file=sys.stderr)
            return 1
        print("The workspace draft equals the committed definition.")

        try:
            workspace.lakeview.get_published(current.dashboard_id)
            print("A published version exists. It does not change until you press Publish "
                  "again in the UI.")
        except NotFound:  # the normal answer for a dashboard that was never published
            print("Not published: it is a draft, and this script gave nobody access to it.")
        return 0
    except Exception as error:  # noqa: BLE001 - print a safe message, then fail
        print(f"Failed. {safe_error(error)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
