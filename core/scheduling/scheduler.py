"""
scheduler.py
JARVIS Hybrid Loop Scheduler

Architecture:
- MASTER LOOP (60s)
- FAST LOOP (15s)

Goal:
- reduce entry delay
- reduce heavy scanning frequency
- improve execution timing
"""

import threading
import time
import logging

log = logging.getLogger("scheduler")


class HybridScheduler:

    def __init__(
        self,
        master_interval=60,
        fast_interval=15,
    ):
        self.master_interval = master_interval
        self.fast_interval = fast_interval

        self.running = False

        self.master_task = None
        self.fast_task = None

    def register_master_task(self, fn):
        self.master_task = fn

    def register_fast_task(self, fn):
        self.fast_task = fn

    def start(self):

        if self.running:
            return

        self.running = True

        threading.Thread(
            target=self._master_loop,
            daemon=True
        ).start()

        threading.Thread(
            target=self._fast_loop,
            daemon=True
        ).start()

        log.info(
            f"[SCHEDULER] started | master={self.master_interval}s | fast={self.fast_interval}s"
        )

    def stop(self):
        self.running = False

    def _master_loop(self):

        while self.running:

            try:
                start = time.time()

                if self.master_task:
                    self.master_task()

                elapsed = time.time() - start
                sleep_time = max(1, self.master_interval - elapsed)

                time.sleep(sleep_time)

            except Exception as e:
                log.exception(f"[MASTER LOOP ERROR] {e}")
                time.sleep(5)

    def _fast_loop(self):

        while self.running:

            try:
                start = time.time()

                if self.fast_task:
                    self.fast_task()

                elapsed = time.time() - start
                sleep_time = max(1, self.fast_interval - elapsed)

                time.sleep(sleep_time)

            except Exception as e:
                log.exception(f"[FAST LOOP ERROR] {e}")
                time.sleep(3)
