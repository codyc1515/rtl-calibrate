import tempfile
import threading
import time
import unittest

from rtl_calibrate.config import Config
from rtl_calibrate.math import predicted_offset
from rtl_calibrate.scheduler import DeviceScheduler
from rtl_calibrate.storage import Storage


DEVICES = [dict(vendor='test',model='simulated',serial=s) for s in ('a','b')]


class SchedulerTests(unittest.TestCase):
    def wait_for(self, predicate):
        deadline=time.monotonic()+5
        while not predicate():
            if time.monotonic()>deadline:
                self.fail('Concurrent job did not complete')
            threading.Event().wait(.005)

    def test_workers_overlap_without_duplicate_serial_jobs(self):
        entered={s:threading.Event() for s in ('a','b')}
        release=threading.Event()
        def worker(device):
            entered[device['serial']].set()
            self.assertTrue(release.wait(5))
            return dict(status='verified',device=device)
        scheduler=DeviceScheduler(Config(),None,threading.Event(),worker=worker)
        try:
            self.assertEqual(scheduler.submit(DEVICES),['a','b'])
            self.assertTrue(all(e.wait(3) for e in entered.values()))
            self.assertEqual(scheduler.submit(DEVICES),[])
            release.set()
            self.wait_for(lambda: all(f.done() for f in scheduler.active.values()))
            self.assertEqual(len(scheduler.collect(now=100)),2)
            self.assertEqual(scheduler.submit(DEVICES,now=101),[])
            # Removal invalidates a completed receiver's schedule.
            scheduler.submit([],now=102)
            self.assertEqual(scheduler.submit(DEVICES,now=103),['a','b'])
        finally:
            release.set()
            scheduler.close()

    def test_concurrency_limit_one_and_queued_device(self):
        release=threading.Event()
        scheduler=DeviceScheduler(Config(max_parallel_devices=1),None,threading.Event(),
                                  worker=lambda d: (release.wait(5) and dict(status='verified',device=d)))
        try:
            self.assertEqual(scheduler.submit(DEVICES,now=100),['a'])
            release.set()
            self.wait_for(lambda: scheduler.active['a'].done())
            scheduler.collect(now=101)
            self.assertEqual(scheduler.submit(DEVICES,now=102),['b'])
        finally:
            release.set()
            scheduler.close()

    def test_simultaneous_calibrations_keep_separate_corrections_and_history(self):
        barrier=threading.Barrier(2,timeout=5)
        lock=threading.Lock()
        seen=set()
        class Backend:
            def scan(self,serial,f,applied_ppm=0,warmup=0,timeout=None,search_ppm=None):
                with lock:
                    first=serial not in seen
                    seen.add(serial)
                if first:
                    barrier.wait()
                error=12.25 if serial=='a' else -8.5
                return [dict(schema=1,frequency_hz=f,pci=1 if f==780000000 else 2,
                    offset_hz=predicted_offset(f,error,applied_ppm),pss_power_db=-20,
                    detection_margin_db=10,mib_crc_ok=True,timestamp=time.time(),applied_ppm=applied_ppm)]
        with tempfile.TemporaryDirectory() as directory:
            config=Config(data_dir=directory,scan_ranges='780000000,950000000',
                          warmup_seconds=0,measurement_seconds=0,min_samples=2,timeout_seconds=5)
            initialized=Storage(directory)
            initialized.db.close()
            scheduler=DeviceScheduler(config,Backend(),threading.Event())
            try:
                scheduler.submit(DEVICES)
                self.wait_for(lambda: all(f.done() for f in scheduler.active.values()))
                reports=scheduler.collect()
                self.assertEqual(len(reports),2)
                actual={r['device']['serial']:r for r in reports}
                self.assertTrue(all(r['status']=='verified' for r in reports))
                self.assertAlmostEqual(actual['a']['recommended_ppm'],12.25)
                self.assertAlmostEqual(actual['b']['recommended_ppm'],-8.5)
                storage=Storage(directory)
                try:
                    self.assertEqual(storage.db.execute('SELECT count(*) FROM runs').fetchone()[0],2)
                    self.assertIsNotNone(storage.previous('a'))
                    self.assertIsNotNone(storage.previous('b'))
                finally:
                    storage.db.close()
            finally:
                scheduler.close()

    def test_failed_worker_does_not_abort_other_receiver(self):
        def worker(device):
            if device['serial']=='a':
                raise RuntimeError('USB worker fault')
            return dict(status='verified',device=device)
        scheduler=DeviceScheduler(Config(),None,threading.Event(),worker=worker)
        try:
            scheduler.submit(DEVICES)
            self.wait_for(lambda: all(f.done() for f in scheduler.active.values()))
            reports=scheduler.collect()
            self.assertEqual({r['status'] for r in reports},{'internal_error','verified'})
            self.assertEqual(scheduler.snapshot()['a']['status'],'internal_error')
        finally:
            scheduler.close()
