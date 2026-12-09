"""Amazon.in review scraper - command line.

    python main.py login                      # one-time manual sign-in
    python main.py scrape --input urls.txt    # collect reviews, then write Excel
    python main.py scrape URL1 URL2 --from 2025-01-01 --to 2025-03-31
    python main.py export [--asin B0XXXXXXXX] # rebuild Excel from the database
    python main.py parse-html saved_page.html # test the parser on a saved page
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import date
from pathlib import Path

from amazon_reviews.config import load_config
from amazon_reviews.exporter import export_excel
from amazon_reviews.inputs import read_inputs
from amazon_reviews.pacing import Pacer
from amazon_reviews.parser import parse_review_page
from amazon_reviews.scraper import Scraper
from amazon_reviews.storage import Storage


def setup_logging(output_dir: str) -> None:
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
        handlers=[logging.StreamHandler(), logging.FileHandler(Path(output_dir) / "run.log", encoding="utf-8")],
    )


def cmd_login(cfg) -> int:
    from amazon_reviews.browser import AmazonSession

    with AmazonSession(cfg) as s:
        greeting = s.interactive_login()
    print(f"Session saved in '{cfg.profile_dir}'. Header shows: {greeting or '(could not read greeting)'}")
    return 0


def cmd_scrape(cfg, args) -> int:
    from amazon_reviews.browser import AmazonSession

    inputs = read_inputs(args.input, args.urls)
    if not inputs:
        print("No URLs given. Use --input urls.txt or pass links on the command line.")
        return 2
    storage = Storage(cfg.db_path)
    summary = None
    try:
        scraper_session = AmazonSession(cfg)
        with scraper_session as session:
            summary = Scraper(cfg, storage, session, Pacer(cfg, storage)).run(inputs)
    except KeyboardInterrupt:
        print("\nInterrupted. Progress is saved; run the same command to resume.")
    finally:
        storage.close()
    if summary:
        print(f"\nProducts ok: {summary.products_ok} | failed: {summary.products_failed} | "
              f"new reviews: {summary.reviews_added} | pages: {summary.pages}")
        if summary.stopped_early:
            print(f"Stopped early: {summary.stopped_early}")
        for d in summary.details:
            print(" -", d)
    if not args.no_export:
        asins = summary.asins if (summary and (cfg.date_from or cfg.date_to)) else None
        print("Excel:", export_excel(cfg, asins))
    return 0


def cmd_export(cfg, args) -> int:
    print("Excel:", export_excel(cfg, [a.upper() for a in args.asin] or None))
    return 0


def cmd_parse_html(cfg, args) -> int:
    html = Path(args.file).read_text(encoding="utf-8", errors="ignore")
    page = parse_review_page(html, cfg.marketplace_domain)
    print("Product:", page.product)
    print("Has next page:", page.has_next)
    print("Reviews parsed:", len(page.reviews))
    for r in page.reviews[:5]:
        print(f" - {r.review_id} | {r.review_date} | {r.country_flag} | {r.rating} | {r.username} | {r.title[:50]}")
    return 0


def _iso(value: str) -> str:
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise argparse.ArgumentTypeError(f"'{value}' is not a valid date; use YYYY-MM-DD")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Amazon.in review scraper")
    ap.add_argument("--config", default="config.toml")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("login")
    sp = sub.add_parser("scrape")
    sp.add_argument("urls", nargs="*")
    sp.add_argument("--input", "-i", help=".txt / .csv / .xlsx with one product link or ASIN per row")
    sp.add_argument("--from", dest="date_from", type=_iso, help="oldest review date to keep (YYYY-MM-DD)")
    sp.add_argument("--to", dest="date_to", type=_iso, help="newest review date to keep (YYYY-MM-DD)")
    sp.add_argument("--no-export", action="store_true")
    ep = sub.add_parser("export")
    ep.add_argument("--asin", nargs="*", default=[])
    hp = sub.add_parser("parse-html")
    hp.add_argument("file")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    if getattr(args, "date_from", None):
        cfg.date_from = args.date_from
    if getattr(args, "date_to", None):
        cfg.date_to = args.date_to
    if cfg.date_from and cfg.date_to and cfg.date_from > cfg.date_to:
        ap.error(f"--from ({cfg.date_from}) is after --to ({cfg.date_to})")
    setup_logging(cfg.output_dir)
    return {
        "login": lambda: cmd_login(cfg),
        "scrape": lambda: cmd_scrape(cfg, args),
        "export": lambda: cmd_export(cfg, args),
        "parse-html": lambda: cmd_parse_html(cfg, args),
    }[args.cmd]()


if __name__ == "__main__":
    sys.exit(main())
