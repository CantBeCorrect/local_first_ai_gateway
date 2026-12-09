"""Select an unexpired, fully tested main-branch artifact for the exact tag commit."""
import json
import os
import re
import subprocess
import sys

REQUIRED_JOBS = {"build", "home_assistant", "frontend", "windows_agent", "verified_build"}
ARTIFACT = "verified-release"


def api(path, **params):
    args = ["gh", "api", "--method", "GET", "--paginate", "--slurp", path]
    for key, value in params.items():
        args.extend(["-f", f"{key}={value}"])
    return json.loads(subprocess.check_output(args, text=True))


def eligible(run, repository, sha):
    return (run.get("path") == ".github/workflows/release.yml"
            and run.get("head_sha") == sha and run.get("head_branch") == "main"
            and (run.get("head_repository") or {}).get("full_name") == repository
            and run.get("event") in {"push", "workflow_dispatch"}
            and run.get("status") == "completed" and run.get("conclusion") == "success"
            and type(run.get("id")) is int and run["id"] > 0)


def has_verified_artifact(artifacts):
    named = [a for a in artifacts if a.get("name") == ARTIFACT]
    return len(named) == 1 and named[0].get("expired") is False


def passed_jobs(jobs):
    return all(len([j for j in jobs if j.get("name") == name]) == 1
               and any(j.get("name") == name and j.get("status") == "completed"
                       and j.get("conclusion") == "success" for j in jobs)
               for name in REQUIRED_JOBS)


def select(repository, sha, get=api):
    base = f"repos/{repository}/actions"
    # Discover from the unfiltered repository listing: server-side workflow/
    # SHA/status filters can omit a known successful run. Verify the precise
    # workflow path and all other eligibility requirements locally.
    pages = get(f"{base}/runs", per_page=100)
    for page in pages:
        for run in page["workflow_runs"]:
            if not eligible(run, repository, sha):
                continue
            run_id = run["id"]
            artifacts = [a for p in get(f"{base}/runs/{run_id}/artifacts", per_page=100)
                         for a in p["artifacts"]]
            if not has_verified_artifact(artifacts):
                continue
            jobs = [j for p in get(f"{base}/runs/{run_id}/jobs", filter="latest", per_page=100)
                    for j in p["jobs"]]
            if passed_jobs(jobs):
                return run_id
    raise RuntimeError("No successful main build with retained verified artifacts for this exact commit. "
                       "Wait for CI, or rerun the main workflow for that commit and then rerun the tag workflow.")


if __name__ == "__main__":
    repository = os.environ["GITHUB_REPOSITORY"]
    sha = os.environ["GITHUB_SHA"]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        sys.exit("Invalid repository or commit SHA")
    try:
        print(select(repository, sha))
    except (RuntimeError, subprocess.CalledProcessError, ValueError, KeyError) as exc:
        sys.exit(str(exc))
