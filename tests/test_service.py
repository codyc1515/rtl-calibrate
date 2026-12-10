import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from rtl_calibrate.backend import Backend, RadioError
from rtl_calibrate.config import Config
from rtl_calibrate.math import predicted_offset
from rtl_calibrate.service import Calibrator
from rtl_calibrate.storage import Storage

class FakeBackend:
    error=12.25
    wrong_sign=False
    def scan(self,serial,f,applied_ppm=0,warmup=0,timeout=None):
        p = -applied_ppm if self.wrong_sign else applied_ppm
        return [dict(schema=1,frequency_hz=f,pci=1 if f==780000000 else 2,
                     offset_hz=predicted_offset(f,self.error,p),pss_power_db=-20,
                     detection_margin_db=10,mib_crc_ok=True,timestamp=time.time(),
                     applied_ppm=applied_ppm)]
    def devices(self):
        return [dict(vendor='test',model='simulated',serial='123')]

class ServiceTests(unittest.TestCase):
    def run_calibration(self,backend):
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        c=Config(data_dir=directory.name,scan_ranges='780000000,950000000',warmup_seconds=0,
                 measurement_seconds=0,min_samples=2,timeout_seconds=10)
        storage=Storage(directory.name)
        self.addCleanup(storage.db.close)
        report=Calibrator(c,backend,storage,threading.Event()).calibrate(backend.devices()[0])
        return report,storage

    def test_full_calibration_and_history(self):
        report,storage=self.run_calibration(FakeBackend())
        self.assertEqual(report['status'],'verified')
        self.assertAlmostEqual(report['recommended_ppm'],12.25)
        self.assertEqual(report['integer_ppm'],12)
        self.assertTrue(all(r['passed'] for r in report['verification']))
        self.assertEqual(storage.previous('123')['id'],report['id'])
        self.assertGreater(storage.db.execute('SELECT count(*) FROM measurements').fetchone()[0],10)
        self.assertEqual(json.loads((storage.path/(report['id']+'.json')).read_text())['id'],report['id'])

    def test_wrong_sign_fails_closed(self):
        backend=FakeBackend()
        backend.wrong_sign=True
        report,_=self.run_calibration(backend)
        self.assertEqual(report['status'],'verification_failed')
        self.assertIsNone(report['recommended_ppm'])

    def test_usb_loss_persisted(self):
        backend=FakeBackend()
        backend.scan=lambda *a,**k: (_ for _ in ()).throw(RadioError('USB disconnected'))
        report,_=self.run_calibration(backend)
        self.assertEqual(report['status'],'device_error')
        self.assertIsNone(report['recommended_ppm'])

    def test_zero_correction_is_explicit_equivalence(self):
        backend=FakeBackend()
        backend.error=.1
        report,_=self.run_calibration(backend)
        self.assertEqual(report['status'],'verified')
        self.assertIn('sign not exercised',report['reason'])

    def test_weak_cells_never_accepted(self):
        backend=FakeBackend()
        original=backend.scan
        def weak(*a,**kw):
            rows=original(*a,**kw)
            rows[0]['detection_margin_db']=0
            return rows
        backend.scan=weak
        with patch('rtl_calibrate.service.time.monotonic',side_effect=range(10000)):
            report,_=self.run_calibration(backend)
        self.assertNotEqual(report['status'],'verified')

class ConfigurationTests(unittest.TestCase):
    def test_band28_first_and_higher_bands_clipped(self):
        f=Config().frequencies()
        self.assertEqual(f[0],758000000)
        self.assertIn(802900000,f)
        self.assertLessEqual(max(f),1766000000)

    def test_custom_raster_and_order(self):
        self.assertEqual(Config(scan_ranges='780000000:780200000,780000000').frequencies(),[780000000,780100000,780200000])
        with self.assertRaises(ValueError):
            Config(scan_ranges='780000001').frequencies()

    def test_invalid_environment(self):
        for key,value in [('TARGET_PPM','nan'),('MIN_SAMPLES','1'),('POLL_SECONDS','0')]:
            with patch.dict('os.environ',{key:value}):
                with self.assertRaises(ValueError):
                    Config.from_env()
