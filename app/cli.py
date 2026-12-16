"""CLI: python -m app.cli {init,generate,tick,pipeline,expire} [--date YYYY-MM-DD] [--now ISO]"""
import argparse
import logging
from datetime import date, datetime

from . import db, generator, grader, scheduler

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def main():
    p = argparse.ArgumentParser(prog="prep")
    p.add_argument("cmd", choices=["init", "generate", "regenerate", "tick", "pipeline", "expire"])
    p.add_argument("--date", default=date.today().isoformat())
    p.add_argument("--now", help="ISO datetime for tick (simulate a time)")
    a = p.parse_args()
    db.init_db()
    day = date.fromisoformat(a.date)
    if a.cmd == "generate":
        generator.generate_day(day)
    elif a.cmd == "regenerate":
        generator.regenerate_day(day)
    elif a.cmd == "tick":
        scheduler.tick(datetime.fromisoformat(a.now) if a.now else None)
    elif a.cmd == "pipeline":
        scheduler.process_pipeline(a.date)
    elif a.cmd == "expire":
        grader.expire_day(day)
    print("ok")


if __name__ == "__main__":
    main()
