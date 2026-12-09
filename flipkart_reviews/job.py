"""Background job for the Streamlit app. The browser lives entirely inside the job's thread.

Every run gets its own folder:  output_flipkart/Flipkart run <date> <time>/
  Flipkart Batch 1_of_35.xlsx, Flipkart Batch 2_of_35.xlsx, ...   (one backup per finished batch)
  Flipkart All Batches.xlsx                                         (everything, when there is more than one batch)
A batch that was cut short (Stop / block / daily budget) is saved as "... (partial).xlsx".
"""
from __future__ import annotations

import logging
import threading
from collections import deque
from datetime import datetime
from pathlib import Path

from .exporter import export_excel
from .scraper import FlipkartScraper, Settings
from .storage import Storage

log = logging.getLogger(__name__)


class _ListHandler(logging.Handler):
    def __init__(self, sink):
        super().__init__(logging.INFO)
        self.sink = sink
        self.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))

    def emit(self, record):
        self.sink.append(self.format(record))


def _default_session(settings):
    from .browser import FlipkartSession
    return FlipkartSession(settings)


class FlipkartJob:
    def __init__(self, settings: Settings, inputs, session_factory=None):
        self.s, self.inputs = settings, list(inputs)
        self.session_factory = session_factory or _default_session
        self.status = "starting"          # starting | running | holding | finished | error
        self.product_index = self.product_total = 0
        self.current_pid = self.current_sort = ""
        self.page = self.pages_fetched = self.new_reviews = self.sightings = self.unique_total = 0
        self.batch_no = self.batches_total = 0
        self.hold_remaining = self.hold_next = 0
        self.skipped = 0
        self.batch_files: list[Path] = []
        self.run_dir: Path | None = None
        self.retry: list[str] = []
        self.log = deque(maxlen=300)
        self.summary = None
        self.error = ""
        self.excel_path = None
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True, name="flipkart-job")

    def start(self):
        self.thread.start()
        return self

    def is_active(self):
        return self.thread.is_alive()

    def stop(self):
        self.stop_event.set()

    def _on_event(self, ev):
        k = ev["kind"]
        if k == "batch_start":
            self.product_total = ev["total"]
            self.batches_total = ev.get("batches", 0)
            self.skipped = ev.get("skipped", 0)
        elif k == "batch_begin":
            self.batch_no = ev["batch"]
            self.hold_remaining = 0
            if self.status == "holding":
                self.status = "running"
        elif k == "batch_hold":
            self.status = "holding"
            self.hold_remaining = ev["remaining"]
            self.hold_next = ev["next_batch"]
        elif k == "batch_done":
            if ev.get("path"):
                self.batch_files.append(Path(ev["path"]))
        elif k == "product_start":
            self.current_pid, self.product_index = ev["pid"], ev["index"]
        elif k == "page":
            self.current_sort, self.page = ev["sort"], ev["page"]
            self.pages_fetched += 1
            self.sightings += ev["cards"]
            self.new_reviews += ev["new"]
            self.unique_total = ev["unique_total"]

    # ------------------------------------------------------------ files
    def _save_excel(self, pids, name):
        """Write one workbook into the run folder and check that the file really exists."""
        self.run_dir.mkdir(parents=True, exist_ok=True)
        path = export_excel(self.s.db_path, self.s.output_dir, pids, self.s.months, path=self.run_dir / name)
        if not path.exists() or path.stat().st_size == 0:
            raise OSError(str(path) + " was not written")
        return path

    def _on_batch_done(self, batch_no, n_batches, pids, partial):
        name = "Flipkart Batch " + str(batch_no) + "_of_" + str(n_batches) + (" (partial)" if partial else "") + ".xlsx"
        return self._save_excel(pids, name)

    # ------------------------------------------------------------ thread
    def _run(self):
        logger = logging.getLogger("flipkart_reviews")
        handler = _ListHandler(self.log)
        old_level = logger.level
        logger.setLevel(logging.INFO)
        logger.addHandler(handler)
        try:
            self.run_dir = Path(self.s.output_dir) / ("Flipkart run " + datetime.now().strftime("%Y-%m-%d %H%M%S"))
            storage = Storage(self.s.db_path)
            try:
                with self.session_factory(self.s) as session:
                    self.status = "running"
                    self.summary = FlipkartScraper(
                        self.s, storage, session, sleep=lambda t: self.stop_event.wait(t),
                        on_event=self._on_event, stop_event=self.stop_event,
                        on_batch_done=self._on_batch_done).run(self.inputs)
            finally:
                storage.close()
            summ = self.summary
            if summ:
                self.retry = summ.retry_list()
            if summ and summ.pids:
                if summ.batches_total > 1:                       # one combined workbook for the whole run
                    name = "Flipkart All Batches" + (" (partial)" if summ.stopped_early else "") + ".xlsx"
                    try:
                        self.excel_path = self._save_excel(summ.pids, name)
                    except Exception as e:
                        log.exception("Combined export failed")
                        summ.details.append("Combined Excel failed: " + str(e) + ". The batch files and the database are intact.")
                if self.excel_path is None and self.batch_files:
                    self.excel_path = self.batch_files[-1]
            self.status = "finished"
        except Exception as e:
            log.exception("Job failed")
            self.error = type(e).__name__ + ": " + str(e)
            self.status = "error"
        finally:
            logger.removeHandler(handler)
            logger.setLevel(old_level)
