"""Local event operator. Run from the installed release with python -m deploy.events."""
import argparse
import json
import os
import sys
from pathlib import Path

import hosted
from deploy.registry import MAX_BYTES, Operator, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, help="simulate in an existing private 0700 directory")
    parser.add_argument("--dry-run", action="store_true", help="check without changing disk or services")
    sub = parser.add_subparsers(dest="verb", required=True)
    create = sub.add_parser("create")
    for option in ("reference", "domain", "release", "opens-at"):
        create.add_argument("--" + option, required=True)
    create.add_argument("--guest-until")
    create.add_argument("--final-until")
    create.add_argument("--backup-until")
    create.add_argument("--allow-upload", action="store_true")
    create.add_argument("--max-bytes", type=int, default=MAX_BYTES)
    create.add_argument("--max-photos", type=int, default=250)
    for name in ("inspect", "publish", "suspend", "rotate", "close", "purge"):
        sub.add_parser(name).add_argument("id")
    sub.add_parser("list")
    sub.add_parser("reconcile")
    args = vars(parser.parse_args())
    verb = args.pop("verb")
    dry, root = args.pop("dry_run"), args.pop("root")
    os.umask(0o077)
    try:
        with Operator(root, dry).locked() as op:
            if verb == "create":
                if args["guest_until"] is None and args["final_until"] is None:
                    args.update(hosted.rehearsal_schedule(args["opens_at"]))
                rows = [op.create(**args)]
            elif verb in ("list", "reconcile"):
                if verb == "reconcile":
                    op.reconcile()
                rows = op.rows.values()
            else:
                rows = [op.change(verb, args["id"])]
            for row in rows:
                result = dict(report(row, op.now), operation=verb, dry_run=dry,
                              simulated=root is not None)
                if dry and verb in ("purge", "reconcile") and "deleted_at" not in row:
                    if op.now >= hosted._utc(row["final_until"]):
                        result["would_remove"] = [str(p) for p in op.paths(row["id"])]
                print(json.dumps(result, sort_keys=True))
    except (OSError, ValueError, RuntimeError, KeyError) as error:
        sys.exit(f"Operator error: {error}")


if __name__ == "__main__":
    main()
