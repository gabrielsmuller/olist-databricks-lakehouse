"""Create or update the scheduled Databricks job from jobs/olist_pipeline.yml.

    . .\\scripts\\load-env.ps1
    python scripts\\deploy_job.py                    # deploy; a new job starts paused, on main
    python scripts\\deploy_job.py --branch main --unpause   # follow main, schedule on
    python scripts\\deploy_job.py --pause            # deploy and switch the schedule off
    python scripts\\deploy_job.py --branch my-branch # the job checks out another branch
    python scripts\\deploy_job.py --run plan         # deploy, then start one run and wait
    python scripts\\deploy_job.py --dry-run          # print the settings, connect to nothing

"Deploy" here means one API call: send the job's settings to the workspace.
The job's code is NOT uploaded: every run checks the repository out from
GitHub (see git_source in the YAML). So deploying is only needed when
jobs/olist_pipeline.yml changes, or to switch the schedule or the branch.

The script is safe to repeat. It looks for a job with the name in the YAML:
if there is one it is overwritten with these settings (its run history is
kept), otherwise it is created. It refuses to guess if two jobs have the name.

Three settings are deliberately kept as they are when the job exists,
because they are decisions made at the keyboard and a routine redeploy must
not undo them: the branch the job checks out (changed only by --branch),
whether the schedule is paused (changed only by --pause or --unpause) and the
failure e-mail (changed only by setting OLIST_NOTIFY_EMAIL).

One combination is refused: a schedule that is ON while the job follows a
branch other than main. A feature branch is for runs started by hand; on a
schedule it would keep landing months with code that is not merged, and
would break the day the branch is deleted. --allow-scheduled-branch overrides
the refusal for the rare case where that is wanted.

Credentials come from the same environment variables as everything else
(DATABRICKS_HOST, DATABRICKS_TOKEN, DATABRICKS_CATALOG). The token is used
here, on your machine, to call the API. It is not put into the job.

To be told by e-mail when a run fails, set OLIST_NOTIFY_EMAIL before
deploying. The address goes into the job's settings in the workspace and
nowhere in the repository. Once set it stays until you deploy with another.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent
JOB_FILE = REPO / "jobs" / "olist_pipeline.yml"
JOB_PROFILE = REPO / "jobs" / "dbt_profile" / "profiles.yml"
REQUIREMENTS = REPO / "requirements.txt"


def require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        sys.exit(f"Environment variable {name} is not set. "
                 "Load them first with:  . .\\scripts\\load-env.ps1")
    return value


def mask(text: str) -> str:
    """Hide what identifies the workspace in text that is about to be printed.

    Task logs and error messages come from Databricks and can name the host
    or carry workspace, job and run ids (long runs of digits). A terminal
    log gets pasted into issues and chats, so they are blanked here.
    """
    text = text.replace(os.environ.get("DATABRICKS_HOST", "\0"), "<host>")
    return re.sub(r"[0-9]{9,}", "<id>", text)


def safe_error(error: Exception) -> str:
    """Error text without the workspace details the SDK appends to messages."""
    text = re.split(r"\.?\s*Config:", str(error), maxsplit=1)[0]
    return f"{type(error).__name__}: {mask(text).strip()[:600]}"


def load_settings(branch: str, catalog: str, warehouse_id: str) -> dict:
    """Read the YAML and fill in its three placeholders."""
    text = JOB_FILE.read_text(encoding="utf-8")
    for name, value in (("GIT_BRANCH", branch), ("DATABRICKS_CATALOG", catalog),
                        ("WAREHOUSE_ID", warehouse_id)):
        text = text.replace("${" + name + "}", value)
    left = re.findall(r"\$\{[^}]*\}", text)
    if left:
        sys.exit(f"{JOB_FILE.name} has placeholders this script does not know: {sorted(set(left))}")
    settings = yaml.safe_load(text)

    # The job installs its own dbt. It must be the dbt the project is
    # developed and tested with, or "passes in CI" says nothing about the job.
    pinned = {line.strip() for line in REQUIREMENTS.read_text(encoding="utf-8").splitlines()}
    for environment in settings.get("environments", []):
        for dependency in environment.get("spec", {}).get("dependencies", []):
            if dependency not in pinned:
                sys.exit(f"{JOB_FILE.name} installs {dependency!r}, which is not a line of "
                         "requirements.txt. Make the two agree.")
    return settings


def main() -> int:
    parser = argparse.ArgumentParser(description="Create or update the scheduled Databricks job.")
    parser.add_argument("--branch",
                        help="Branch the job checks out on every run. Without it an existing "
                             "job keeps its branch and a new job gets main.")
    parser.add_argument("--allow-scheduled-branch", action="store_true",
                        help="Allow the schedule to be on while the branch is not main.")
    schedule = parser.add_mutually_exclusive_group()
    schedule.add_argument("--unpause", action="store_true", help="Switch the schedule on.")
    schedule.add_argument("--pause", action="store_true", help="Switch the schedule off.")
    parser.add_argument("--run", choices=["next", "plan", "none"], metavar="LAND",
                        help="After deploying, start one run with land=LAND (next, plan or none) "
                             "and wait for it.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print the settings that would be sent; connect to nothing.")
    args = parser.parse_args()
    if args.branch is not None and not re.fullmatch(r"[A-Za-z0-9._/-]+", args.branch):
        sys.exit("--branch has characters a branch name should not have.")

    if args.dry_run:
        settings = load_settings(args.branch or "main",
                                 os.environ.get("DATABRICKS_CATALOG", "<catalog>"),
                                 "<looked up at deploy time>")
        print(json.dumps(settings, indent=2))
        print("Dry run: nothing sent.")
        return 0

    host = require_env("DATABRICKS_HOST")
    token = require_env("DATABRICKS_TOKEN")
    catalog = require_env("DATABRICKS_CATALOG")

    from databricks.sdk import WorkspaceClient

    try:
        workspace = WorkspaceClient(host=f"https://{host}", token=token, auth_type="pat")

        # Free Edition has exactly one SQL warehouse. Looking its id up here
        # keeps the id out of the repository.
        warehouses = list(workspace.warehouses.list())
        if len(warehouses) != 1:
            sys.exit(f"Expected exactly one SQL warehouse, found {len(warehouses)}.")

        # Read the job as it is now, before deciding anything: the branch,
        # the pause state and the failure e-mail are kept unless this call
        # changes them (see the top of this file).
        name = yaml.safe_load(JOB_FILE.read_text(encoding="utf-8"))["name"]
        matches = [job for job in workspace.jobs.list(name=name) if job.settings.name == name]
        if len(matches) > 1:
            sys.exit(f"{len(matches)} jobs are named {name!r}. Delete the extras in the "
                     "Jobs UI, then deploy again.")
        current = workspace.jobs.get(matches[0].job_id).settings if matches else None
        current_branch = (current.git_source.git_branch
                          if current and current.git_source else None)
        branch = args.branch or current_branch or "main"

        settings = load_settings(branch, catalog, warehouses[0].id)

        # The landing task loads into DATABRICKS_CATALOG; the dbt task builds
        # in the catalog written in its profile. They must be the same one.
        profile = yaml.safe_load(JOB_PROFILE.read_text(encoding="utf-8"))
        profile_catalog = profile["olist"]["outputs"]["prod"]["catalog"]
        if profile_catalog != catalog:
            sys.exit(f"jobs/dbt_profile/profiles.yml builds in catalog {profile_catalog!r} but "
                     "DATABRICKS_CATALOG is another. Edit the profile to match.")

        if args.unpause or args.pause:
            settings["schedule"]["pause_status"] = "UNPAUSED" if args.unpause else "PAUSED"
        elif current and current.schedule and current.schedule.pause_status:
            settings["schedule"]["pause_status"] = current.schedule.pause_status.value
        notify = os.environ.get("OLIST_NOTIFY_EMAIL", "").strip()
        if notify:
            settings["email_notifications"] = {"on_failure": [notify]}
        elif current and current.email_notifications and current.email_notifications.on_failure:
            settings["email_notifications"] = {
                "on_failure": list(current.email_notifications.on_failure)
            }
            notify = "kept"

        # The one refused combination: schedule on, branch not main.
        if (settings["schedule"]["pause_status"] == "UNPAUSED" and branch != "main"
                and not args.allow_scheduled_branch):
            sys.exit(f"Refused: the schedule would be ON while the job follows {branch!r}, "
                     "not main. Nothing was changed. Deploy with --branch main, or with "
                     "--pause, or add --allow-scheduled-branch if you mean it.")
        if current_branch and current_branch != branch:
            print(f"NOTE: the job's branch changes from {current_branch!r} to {branch!r}.")

        if matches:
            job_id = matches[0].job_id
            # "reset" replaces ALL settings of the job with the ones sent, so
            # the job is exactly what the YAML says, with no leftovers from
            # an earlier version or from edits made in the UI.
            workspace.api_client.do("POST", "/api/2.2/jobs/reset",
                                    body={"job_id": job_id, "new_settings": settings})
            print(f"Updated job {name!r}.")
        else:
            job_id = workspace.api_client.do("POST", "/api/2.2/jobs/create",
                                             body=settings)["job_id"]
            print(f"Created job {name!r}.")
        print(f"  branch: {branch}   schedule: {settings['schedule']['quartz_cron_expression']} "
              f"{settings['schedule']['timezone_id']}, {settings['schedule']['pause_status']}   "
              f"failure e-mail: {('kept' if notify == 'kept' else 'set') if notify else 'not set'}")

        if not args.run:
            return 0

        run_id = workspace.jobs.run_now(job_id=job_id, job_parameters={"land": args.run}).run_id
        print(f"Started a run with land={args.run}. Waiting (it can also be watched in the "
              "workspace under Jobs & Pipelines).")
        seen: dict[str, str] = {}
        while True:
            run = workspace.jobs.get_run(run_id)
            for task in run.tasks or []:
                state = task.state
                label = str((state.result_state or state.life_cycle_state).value)
                if seen.get(task.task_key) != label:
                    seen[task.task_key] = label
                    print(f"  {time.strftime('%H:%M:%S')}  {task.task_key:<18}{label}")
            if run.state.life_cycle_state.value in ("TERMINATED", "INTERNAL_ERROR", "SKIPPED"):
                break
            time.sleep(15)

        result = run.state.result_state.value if run.state.result_state else "NO RESULT"
        # What each task printed: the landing report, the dbt log.
        for task in run.tasks or []:
            try:
                output = workspace.jobs.get_run_output(task.run_id)
            except Exception as error:  # noqa: BLE001 - the run result matters more
                print(f"  (no output for {task.task_key}: {safe_error(error)})")
                continue
            text = (output.logs or "") + (("\n" + output.error) if output.error else "")
            if text.strip():
                print(f"\n----- {task.task_key} (last lines) -----")
                print(mask("\n".join(text.strip().splitlines()[-40:])))
        print(f"\nRun finished: {result}")
        return 0 if result == "SUCCESS" else 1
    except Exception as error:  # noqa: BLE001 - print a safe message, then fail
        print(f"Failed. {safe_error(error)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
