"""Use the public dispatch protocol. A receipt is also a launch fence."""
import json
import shlex
import subprocess

from .revision import read, require, token


def call(host, *args):
    result = subprocess.run(["hev", "dispatch", *args, "--host", host, "--json"],
                            text=True, capture_output=True, timeout=330)
    if result.returncode:
        raise RuntimeError(f"{host}: {result.stderr.strip() or result.stdout.strip() or 'dispatch failed'}")
    return result.stdout


def reconnect(receipt):
    run = read(receipt)
    token(run["host"])
    token(run["name"])
    response = json.loads(call(run["host"], "show", run["name"]))
    require(not response.get("error"), response.get("error"))
    # Match hev-edit/dispatch.mjs, including ambiguous launch and review flags.
    if response.get("active"):
        return dict(**run, status="running")
    result = json.loads(response.get("files", {}).get("result.json", "null"))
    require(result and result.get("end") and not result["end"].startswith("0001-"),
            "worker has no completed result; inspect dispatch show")
    if result.get("launch_unconfirmed"):
        return dict(**run, status="launch-unconfirmed")
    if result.get("timeout") or result.get("needs_review") or result.get("outcome") in (
        "blocked", "needs-decision", "failed") or result.get("exit_code") != 0:
        raise RuntimeError(f"{run['name']}: inspect dispatch show for worker failure: {result}")
    return dict(**run, status="done")


def dispatch(args):
    for value in (args.name, args.host, args.model, args.repo, args.base):
        require(all(value.split("/")), "empty dispatch field")
        for part in value.split("/"):
            token(part)
    for value in (args.name, args.host, args.repo):
        token(value)
    for path in (args.project, args.folder):
        require(path.is_absolute() and str(path).isprintable(), "use absolute paths on the worker")
    command = shlex.join(["hev-media", "render", str(args.project), str(args.folder),
                          "--host", args.host, "--json"])
    order = args.receipt.with_name(args.receipt.name+".md").resolve()
    run = dict(name=args.name, host=args.host, model=args.model)
    with args.receipt.open("x") as stream:
        json.dump(run, stream)
    with order.open("x") as stream:
        stream.write(f"""---
name: {args.name}
host: {args.host}
repo: {args.repo}
base: {args.base}
harness: codex
model: {args.model}
validation: none
timeout: 180
---
Use the installed CLI. Run only this local render, with no further dispatch:
{command}
Keep inputs read-only. No installs, commits, pushes, PRs or transfers.
Write dispatch report.md and status.md beside the worktree. Report blocked on error.
## Acceptance
- Render returns success and revision.json records done. Finish status.md with done.
""")
    # Some Kit versions print a plain admission message even with --json.
    message = call(args.host, str(order))
    if message.lstrip().startswith("{"):
        response = json.loads(message)
        require(not response.get("error") and response.get("admitted") is not False,
                response.get("error") or "Kit declined admission")
    return dict(**run, status="admitted", message=message.strip())
