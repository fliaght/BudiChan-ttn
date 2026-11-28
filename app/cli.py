"""Admin command line.

  python -m app.cli poll [source_id ...]       Poll once now (does not start the website)
  python -m app.cli reparse <source_id>        Parse the saved raw bodies again (use after changing field_map;
                                               only adds, never deletes)
  python -m app.cli reparse <source_id> --rebuild --yes
                                               First delete all measurements of the source, then rebuild them
                                               from the raw bodies (data older than the raw-body retention is lost)
  python -m app.cli clear <source_id> --yes    Delete ALL data of one source (measurements, devices, raw bodies,
                                               log). For example, to remove the Demis demo data
  python -m app.cli prune                      Remove old data now, using the retention settings
  python -m app.cli stats                      Print a short summary of the database
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys

from . import repository as repo
from .config import load_settings
from .db import Database
from .ingest import Ingestor
from .scheduler import Scheduler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="Data center admin commands")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_poll = sub.add_parser("poll", help="Poll once now")
    p_poll.add_argument("sources", nargs="*", help="Source IDs; empty = all enabled polling sources")
    p_re = sub.add_parser("reparse", help="Parse the saved raw bodies again")
    p_re.add_argument("source")
    p_re.add_argument("--rebuild", action="store_true", help="Delete all measurements of the source first, then rebuild")
    p_re.add_argument("--yes", action="store_true", help="Confirm --rebuild")
    p_clear = sub.add_parser("clear", help="Delete ALL data of one source")
    p_clear.add_argument("source")
    p_clear.add_argument("--yes", action="store_true", help="Confirm")
    sub.add_parser("prune", help="Remove old data using the retention settings")
    sub.add_parser("stats", help="Print a short summary of the database")
    args = parser.parse_args(argv)

    settings = load_settings()
    db = Database(settings.db_path)
    db.migrate()
    ingestor = Ingestor(settings, db)

    if args.cmd == "poll":
        targets = [settings.source(s) for s in args.sources] if args.sources else \
            [s for s in settings.sources if s.polling]
        if None in targets:
            print("Unknown source ID", file=sys.stderr)
            return 2

        async def run():
            await ingestor.start()
            try:
                for s in targets:
                    o = await ingestor.poll(s)
                    print(f"[{s.id}] ok={o.ok} unchanged={o.unchanged} added={o.readings_new} "
                          f"devices={o.devices} error={o.error or '-'}")
                    for w in o.warnings:
                        print(f"   warning: {w}")
            finally:
                await ingestor.close()

        asyncio.run(run())
        return 0

    if args.cmd == "reparse":
        source = settings.source(args.source)
        if source is None:
            print(f"Unknown source ID: {args.source}", file=sys.stderr)
            return 2
        if args.rebuild and not args.yes:
            print("--rebuild first deletes ALL measurements of this source. Only data inside the raw-body "
                  "retention period can be rebuilt. Add --yes to confirm.", file=sys.stderr)
            return 2
        print(json.dumps(ingestor.reparse(source, rebuild=args.rebuild), ensure_ascii=False))
        return 0

    if args.cmd == "clear":
        if not args.yes:
            print(f"This deletes ALL data of source '{args.source}' and cannot be undone. Add --yes to confirm.\n"
                  "If the source has a generator and the service is running, it makes new data again at its "
                  "next report time. Set enabled: false in config.yaml and restart first to stop that.",
                  file=sys.stderr)
            return 2
        with db.connect() as conn:
            print(json.dumps(repo.delete_source(conn, args.source), ensure_ascii=False))
        return 0

    if args.cmd == "prune":
        print(json.dumps(Scheduler(settings, db, ingestor).prune(), ensure_ascii=False))
        return 0

    if args.cmd == "stats":
        with db.connect() as conn:
            info = {"db": str(settings.db_path), "size_bytes": db.size_bytes(), "tables": repo.table_counts(conn),
                    "metrics": {r["metric"]: r["n"] for r in repo.distinct_metrics(conn)}}
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
