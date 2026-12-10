"""Bounded per-serial workers, independent SQLite connections, shared RF hints."""
from concurrent.futures import ThreadPoolExecutor
import threading
import logging
import time

from .service import Calibrator
from .storage import Storage, clean

log=logging.getLogger(__name__)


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
        self.states = {}
        self._state_lock = threading.Lock()
        self._disconnected = set()
        self.worker = worker or self._calibrate

    def _calibrate(self, device):
        # SQLite transactions/connections never cross worker threads.
        storage = Storage(self.config.data_dir)
        try:
            return Calibrator(self.config, self.backend, storage, self.stop,
                              hints=self.hints, progress=self.update).calibrate(device)
        finally:
            close=getattr(self.backend,'close_device',None)
            if close is not None:
                close(device['serial'])
            storage.db.close()

    def update(self, state):
        with self._state_lock:
            current=self.states.setdefault(state['serial'],{})
            if 'elapsed_seconds' in state:
                current['_started_monotonic']=time.monotonic()-state['elapsed_seconds']
            current.update(clean(state))
            current['updated_at']=time.time()

    def snapshot(self):
        with self._state_lock:
            snapshot={serial:dict(state) for serial,state in self.states.items()}
        now=time.monotonic()
        for serial,state in snapshot.items():
            if '_started_monotonic' in state:
                started=state.pop('_started_monotonic')
                if serial in self.active:
                    state['elapsed_seconds']=max(0,now-started)
            if serial in self.due:
                state['next_calibration_in_seconds']=max(0,self.due[serial]-now)
        return snapshot

    def submit(self, devices, now=None):
        now = time.monotonic() if now is None else now
        present = {d['serial'] for d in devices}
        self.due = {k:v for k,v in self.due.items() if k in present}
        self._disconnected.update(set(self.active)-present)
        submitted = []
        for device in devices:
            serial = device['serial']
            if self.stop.is_set() or len(self.active) >= self.config.max_parallel_devices:
                break
            if serial in self.active or now < self.due.get(serial, 0):
                continue
            self.update(dict(serial=serial,stage='starting',status='running',reason=None,candidate=None,
                             recommended_ppm=None))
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
            try:
                report = future.result()
            except Exception as e:
                log.exception('%s: calibration worker failed',serial)
                report=dict(device=dict(serial=serial,model='unknown'),status='internal_error',
                            reason=f'{type(e).__name__}: {e}',estimate=None,measurements=[],
                            recommended_ppm=None,integer_ppm=None,timestamp=time.time())
            delay = self.config.interval_seconds if report['status']=='verified' else self.config.poll_seconds
            self.due[serial] = now if serial in self._disconnected else now + delay
            self._disconnected.discard(serial)
            self.update(dict(serial=serial,stage='idle',status=report['status'],
                             reason=report.get('reason'),recommended_ppm=report.get('recommended_ppm'),
                             next_calibration_in_seconds=max(0,self.due[serial]-now)))
            completed.append(report)
        return completed

    def close(self):
        self.stop.set()
        self.pool.shutdown(wait=True, cancel_futures=True)
