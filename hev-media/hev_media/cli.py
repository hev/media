import argparse
import json
import os
from pathlib import Path
import sys

from . import remote
from .revision import pull, read, render, revise, status, validate, verify
from .timeline import probe


def arguments():
    parser = argparse.ArgumentParser(prog="hev-media", description="Render portrait MAX2 edits")
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name, description, *paths, aliases=()):
        p = commands.add_parser(name, help=description, aliases=aliases)
        for key in paths:
            p.add_argument(key, type=Path)
        p.add_argument("--json", action="store_true", help="compact JSON output")
        return p

    p = command("render", "render or resume a project", "project", "folder")
    p.add_argument("--host", required=True, help="local source root key")
    p.add_argument("--reuse", type=Path, help="verified previous revision")
    command("show", "read revision state", "folder", aliases=["status"])
    command("inspect", "verify files and probe reviews", "folder")
    command("pull", "verify and relocate a local or mounted revision", "folder", "destination")
    p = command("revise", "save a new project with replacement angle keys", "folder", "output")
    p.add_argument("--shot", required=True)
    p.add_argument("--keys", required=True, help="JSON array of [frame,yaw,pitch,verticalFov]")
    p = command("dispatch", "submit pre-staged worker paths to Kit", "receipt", "project", "folder")
    for flag in ("name", "host", "model", "repo", "base"):
        p.add_argument("--"+flag, required=True)
    command("reconnect", "query an existing Kit run", "receipt")
    return parser.parse_args()


def execute(args):
    match args.command:
        case "dispatch":
            return remote.dispatch(args)
        case "reconnect":
            return remote.reconnect(args.receipt)
        case "render":
            return render(validate(read(args.project)), args.folder.resolve(), args.host, args.reuse)
        case "show" | "status":
            return status(args.folder)
        case "inspect":
            state = verify(args.folder)
            return dict(status="verified", files=state["files"], reviews={
                name:probe(args.folder / name) for name in ("preview.mp4", "preview.mov")})
        case "pull":
            return pull(args.folder, args.destination.resolve())
        case "revise":
            return revise(args.folder, args.output, args.shot, json.loads(args.keys))


def main():
    os.umask(0o077)
    args = arguments()
    try:
        print(json.dumps(execute(args), indent=None if args.json else 2))
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        error = str(exc) or type(exc).__name__
        if args.command in ("dispatch", "reconnect"):
            error += f"; check host and reconnect with {args.receipt} if admitted"
        print(json.dumps(dict(error=error, command=args.command)), file=sys.stderr)
        return 1
