from __future__ import annotations

import logging
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path

log = logging.getLogger(__name__)


@dataclass
class Config:
    marketplace_domain: str = "www.amazon.in"
    profile_dir: str = "browser_profile"
    headless: bool = False
    browser_channel: str = ""
    sort_by: str = "recent"
    reviewer_type: str = "all_reviews"
    max_reviews_per_product: int = 0
    max_pages_per_product: int = 0
    date_from: str = ""
    date_to: str = ""
    stop_when_known: bool = True
    page_delay_min: float = 4
    page_delay_max: float = 9
    product_delay_min: float = 20
    product_delay_max: float = 45
    product_delay_per_page: float = 0       # extra seconds per page a product used beyond its first (0 = flat pause)
    product_delay_cap: float = 0            # upper limit for the pause after any product (0 = no cap)
    long_break_every_pages: int = 10
    long_break_min: float = 30
    long_break_max: float = 60
    max_pages_per_hour: int = 100
    max_pages_per_day: int = 600
    max_products_per_session: int = 25      # BATCH SIZE: 0 = everything in one batch
    batch_pause_minutes: int = 10           # shortest hold between batches (0 = continue straight away)
    batch_pause_max_minutes: int = 0        # longest hold; 0 = always exactly batch_pause_minutes
    batch_pause_full_pages: int = 0         # pages a batch must use to earn the FULL hold (0 = always full hold)
    captcha_wait_minutes: int = 10
    max_consecutive_blocks: int = 3
    include_totals_in_reviews: bool = False
    db_path: str = "output/reviews.db"
    output_dir: str = "output"
    debug_dir: str = "debug"
    cdp_url: str = ""


def load_config(path: str | Path | None = "config.toml") -> Config:
    cfg = Config()
    if path is None or not Path(path).exists():
        return cfg
    with open(path, "rb") as fh:
        data = tomllib.load(fh).get("settings", {})
    known = {f.name: f for f in fields(Config)}
    for key, value in data.items():
        if key not in known:
            log.warning("Unknown setting ignored: %s", key)
            continue
        default = getattr(cfg, key)
        if isinstance(default, bool):
            value = bool(value)
        elif isinstance(default, int):
            value = int(value)
        elif isinstance(default, float):
            value = float(value)
        else:
            value = str(value)
        setattr(cfg, key, value)
    if cfg.page_delay_max < cfg.page_delay_min:
        cfg.page_delay_max = cfg.page_delay_min
    if cfg.product_delay_max < cfg.product_delay_min:
        cfg.product_delay_max = cfg.product_delay_min
    if cfg.long_break_max < cfg.long_break_min:
        cfg.long_break_max = cfg.long_break_min
    return cfg
