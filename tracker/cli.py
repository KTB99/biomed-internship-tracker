"""Command line: python -m tracker <command>."""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

from tracker import catalog
from tracker.config import load_settings
from tracker.http import Client
from tracker.pipeline import Paths, load_status, outputs, refresh, reset_baseline
from tracker.reconcile import close_manually
from tracker.submit import Refused, parse_form, submitted_listing


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tracker", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("refresh", help="read every company and update the catalog")
    run.add_argument("--today", type=_iso_date, default=date.today().isoformat())
    run.add_argument("--dry-run", action="store_true", help="read and screen, write nothing")

    commands.add_parser("validate", help="check data/listings.json against the schema")

    draw = commands.add_parser("render", help="regenerate README.md and CLOSED.md")
    draw.add_argument("--check", action="store_true", help="fail if the views are stale")

    shut = commands.add_parser("close", help="close a listing by hand")
    shut.add_argument("listing_id")
    shut.add_argument("--today", type=_iso_date, default=date.today().isoformat())

    add = commands.add_parser("add", help='add a listing from an "Add internship" issue')
    add.add_argument("--issue", type=_issue_number, required=True, help="the issue's number")
    add.add_argument(
        "body", nargs="?", default="-", help="a file holding the issue body, or - for stdin"
    )
    add.add_argument("--today", type=_iso_date, default=date.today().isoformat())

    reset = commands.add_parser(
        "reset-baseline",
        help="accept empty reads until the next successful nonempty read",
    )
    reset.add_argument("company", help="the company's name as in companies.toml")

    args = parser.parse_args(argv)
    settings = load_settings()
    paths = Paths.default()
    handlers = {
        "refresh": _refresh,
        "validate": _validate,
        "render": _render,
        "close": _close,
        "add": _add,
        "reset-baseline": _reset_baseline,
    }
    return handlers[args.command](args, settings, paths)


def _refresh(args, settings, paths) -> int:
    result = refresh(settings, Client(), paths, today=args.today, dry_run=args.dry_run)
    for run in result.runs:
        if run.ok:
            print(f"[ok]     {run.company}: {run.fetched} fetched, {len(run.accepted)} accepted")
        else:
            print(f"[failed] {run.company}: {run.error}")
    print(f"Readers: {result.attempted} attempted, {result.failures} failed")
    print(f"{len(result.rejected)} postings rejected by screening")
    if result.all_failed:
        print("Every attempted read failed; nothing was written.")
        return 1
    if result.written:
        print(f"Wrote {paths.listings.name}, {paths.status.name}, README.md, CLOSED.md")
    return 0


def _validate(args, settings, paths) -> int:
    listings = catalog.load(paths.listings)
    found = catalog.problems(listings)
    for problem in found:
        print(problem)
    print(f"{len(listings)} listings, {len(found)} problems")
    return 1 if found else 0


def _render(args, settings, paths) -> int:
    listings = catalog.load(paths.listings)
    catalog.check(listings)
    files = outputs(paths, settings, listings, load_status(paths.status))
    views = {path: text for path, text in files.items() if path in (paths.readme, paths.closed)}
    stale = [path for path, text in views.items() if _read(path) != text]
    if args.check:
        for path in stale:
            print(f"{path.name} is out of date; run `python -m tracker render`")
        return 1 if stale else 0
    catalog.write_all(views)
    print(f"Rendered {', '.join(path.name for path in views)}")
    return 0


def _close(args, settings, paths) -> int:
    listings = catalog.load(paths.listings)
    try:
        listings = close_manually(listings, args.listing_id, args.today)
    except KeyError:
        print(f"No listing with id {args.listing_id}")
        return 1
    catalog.check(listings)
    files = outputs(paths, settings, listings, load_status(paths.status))
    catalog.write_all({path: text for path, text in files.items() if path != paths.status})
    print(f"Closed {args.listing_id}")
    return 0


def _add(args, settings, paths) -> int:
    body = sys.stdin.read() if args.body == "-" else Path(args.body).read_text(encoding="utf-8")
    listings = catalog.load(paths.listings)
    try:
        record = submitted_listing(
            parse_form(body), listings, settings, issue=args.issue, today=args.today
        )
    except Refused as refusal:
        print(f"Refused issue #{args.issue}: {refusal}")
        return 1
    listings = [*listings, record]
    catalog.check(listings)
    files = outputs(paths, settings, listings, load_status(paths.status))
    catalog.write_all({path: text for path, text in files.items() if path != paths.status})
    print(f"Added {record['id']} from issue #{args.issue}")
    return 0


def _reset_baseline(args, settings, paths) -> int:
    if not reset_baseline(paths.status, args.company):
        print(f"No company named {args.company!r} in {paths.status.name}")
        return 1
    print(f"Reset {args.company}. Empty reads allowed until a successful nonempty read.")
    return 0


def _read(path: Path) -> str | None:
    return path.read_text(encoding="utf-8") if path.exists() else None


def _iso_date(value: str) -> str:
    return date.fromisoformat(value).isoformat()


def _issue_number(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("an issue number is 1 or more")
    return number
