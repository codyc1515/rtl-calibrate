"""Bounded per-serial workers, independent SQLite connections, shared RF hints."""
from concurrent.futures import ThreadPoolExecutor
import threading
import time

from .service import Calibrator
from .storage import Storage


class CarrierHints:
    """Share only confirmed frequencies, never another receiver's PPM values."""
    def __init__(self):
        self._lock = threading.Lock()
        self._frequencies = {}

    def add(self, frequency):
        with self._lock:
            self._frequencies[frequency] = None

    def get(self):
        with self._lock:
            return list(self._frequencies)


class DeviceScheduler:
    def __init__(self, config, backend, stop, worker=None):
        self.config, self.backend, self.stop = config, backend, stop
        self.hints = CarrierHints()
        self.pool = ThreadPoolExecutor(max_workers=config.max_parallel_devices)
        self.active = {}
        self.due = {}
        self.worker = worker or self._calibrate

    def _calibrate(self, device):
        # SQLite transactions/connections never cross worker threads.
        storage = Storage(self.config.data_dir)
        try:
            return Calibrator(self.config, self.backend, storage, self.stop,
                              hints=self.hints).calibrate(device)
        finally:
            storage.db.close()

    def submit(self, devices, now=None):
        now = time.monotonic() if now is None else now
        present = {d['serial'] for d in devices}
        self.due = {k:v for k,v in self.due.items() if k in present}
        submitted = []
        for device in devices:
            serial = device['serial']
            if self.stop.is_set() or len(self.active) >= self.config.max_parallel_devices:
                break
            if serial in self.active or now < self.due.get(serial, 0):
                continue
            self.active[serial] = self.pool.submit(self.worker, device)
            submitted.append(serial)
        return submitted

    def collect(self, now=None):
        now = time.monotonic() if now is None else now
        completed = []
        for serial, future in list(self.active.items()):
            if not future.done():
                continue
            del self.active[serial]
            report = future.result()
            delay = self.config.interval_seconds if report['status']=='verified' else self.config.poll_seconds
            self.due[serial] = now + delay
            completed.append(report)
        return completed

    def close(self):
        self.stop.set()
        self.pool.shutdown(wait=True, cancel_futures=True)
