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
    def scan(self,serial,f,applied_ppm=0,warmup=0,timeout=None,search_ppm=None):
        p = -applied_ppm if self.wrong_sign else applied_ppm
        return [dict(schema=1,frequency_hz=f,pci=1 if f==780000000 else 2,
                     offset_hz=predicted_offset(f,self.error,p),pss_power_db=-20,
                     detection_margin_db=10,mib_crc_ok=True,timestamp=time.time(),
                     applied_ppm=applied_ppm)]
    def survey(self,serial,frequencies,timeout):
        return []
    def devices(self):
        return [dict(vendor='test',model='simulated',serial='123')]

class ServiceTests(unittest.TestCase):
    def run_calibration(self,backend):
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        c=Config(data_dir=directory.name,scan_ranges='780000000,950000000',warmup_seconds=0,
                 measurement_seconds=0,min_samples=2,timeout_seconds=.1 if backend.wrong_sign else 10)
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
        self.assertIn(report['status'],('verification_failed','timeout'))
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
        for key,value in [('TARGET_PPM','nan'),('MIN_SAMPLES','1'),('POLL_SECONDS','0'),('QUICK_SCAN_PPM','0'),('MAX_PARALLEL_DEVICES','0')]:
            with patch.dict('os.environ',{key:value}):
                with self.assertRaises(ValueError):
                    Config.from_env()

class AcquisitionTests(unittest.TestCase):
    def run_with(self, backend, config, stop=None, hints=None):
        storage = Storage(config.data_dir)
        self.addCleanup(storage.db.close)
        return Calibrator(config, backend, storage, stop or threading.Event(), hints=hints).calibrate(backend.devices()[0])

    def test_wide_fallback_preserves_large_error_acquisition(self):
        class OffsetBackend(FakeBackend):
            error = 75.25
            def __init__(self):
                self.calls = []
            def scan(self, serial, f, applied_ppm=0, warmup=0, timeout=None, search_ppm=None):
                self.calls.append((f, applied_ppm, search_ppm))
                if search_ppm is not None and abs(self.error-applied_ppm)>search_ppm:
                    return []
                return super().scan(serial,f,applied_ppm,warmup,timeout,search_ppm)
        with tempfile.TemporaryDirectory() as directory:
            c=Config(data_dir=directory, scan_ranges='780000000,950000000', warmup_seconds=0,
                     measurement_seconds=0, min_samples=2, timeout_seconds=5)
            backend=OffsetBackend()
            r=self.run_with(backend,c)
            self.assertEqual(r['status'],'verified')
            self.assertAlmostEqual(r['recommended_ppm'],75.25)
            self.assertEqual(backend.calls[:2],[(780000000,0,10),(950000000,0,10)])
            self.assertTrue(any(p==75 and uncertainty==10 for _,p,uncertainty in backend.calls))
            self.assertTrue(any(uncertainty==150 for _,_,uncertainty in backend.calls))

    def test_hints_are_probed_first_and_never_supply_correction(self):
        from rtl_calibrate.scheduler import CarrierHints
        hints=CarrierHints()
        hints.add(950000000)
        hints.add(2000000000)  # Outside this receiver's selected frequency set.
        class HintedBackend(FakeBackend):
            def __init__(self):
                self.calls=[]
            def scan(self, serial, f, applied_ppm=0, warmup=0, timeout=None, search_ppm=None):
                self.calls.append((f,applied_ppm))
                return super().scan(serial,f,applied_ppm,warmup,timeout,search_ppm)
        with tempfile.TemporaryDirectory() as directory:
            c=Config(data_dir=directory, scan_ranges='780000000,950000000', warmup_seconds=0,
                     measurement_seconds=0,min_samples=2,timeout_seconds=5)
            backend=HintedBackend()
            r=self.run_with(backend,c,hints=hints)
            self.assertEqual(r['status'],'verified')
            self.assertEqual(backend.calls[0],(950000000,0))
            self.assertNotIn(2000000000,[f for f,_ in backend.calls])

    def test_stops_discovery_after_reference_diversity_is_met(self):
        class LimitedBackend(FakeBackend):
            def scan(self, serial, f, *args, **kwargs):
                if f==960000000:
                    raise AssertionError('Continued broad discovery after finding sufficient references')
                return super().scan(serial,f,*args,**kwargs)
        with tempfile.TemporaryDirectory() as directory:
            c=Config(data_dir=directory,scan_ranges='780000000,950000000,960000000',
                     warmup_seconds=0,measurement_seconds=0,min_samples=2,timeout_seconds=5)
            self.assertEqual(self.run_with(LimitedBackend(),c)['status'],'verified')

    def test_entire_raster_survives_prioritization_and_wide_fallback(self):
        stop=threading.Event()
        class EmptyBackend(FakeBackend):
            def __init__(self):
                self.calls=[]
            def scan(self,serial,f,applied_ppm=0,warmup=0,timeout=None,search_ppm=None):
                self.calls.append((f,search_ppm))
                if len(self.calls)>=2*len(frequencies):
                    stop.set()
                return []
        with tempfile.TemporaryDirectory() as directory:
            c=Config(data_dir=directory,bands='28',warmup_seconds=0,timeout_seconds=10)
            frequencies=c.frequencies()
            backend=EmptyBackend()
            self.run_with(backend,c,stop=stop)
            for ppm in (10,150):
                self.assertEqual({f for f,p in backend.calls if p==ppm},set(frequencies))

    # AcquisitionTests also exercises environment values used for tuning search cost.
    def test_fractional_acquisition_configuration(self):
        with patch.dict('os.environ',{'QUICK_SCAN_PPM':'2.5','WARMUP_SECONDS':'0.5'}):
            c=Config.from_env()
            self.assertEqual(c.quick_scan_ppm,2.5)
            self.assertEqual(c.warmup_seconds,.5)

class SpectrumAcquisitionTests(unittest.TestCase):
    def test_power_candidates_are_decoded_first_but_never_accepted_as_measurements(self):
        from rtl_calibrate.spectrum import parse_power_csv
        class SurveyBackend(FakeBackend):
            def __init__(self):
                self.calls=[]
            def survey(self,serial,frequencies,timeout):
                powers=[-80]*20+[-40]*90+[-80]*30
                csv="2026-12-10, 00:00:00, 760000000, 774000000, 100000, 100, "+", ".join(map(str,powers))
                return parse_power_csv(csv)
            def scan(self,serial,f,applied_ppm=0,warmup=0,timeout=None,search_ppm=None):
                self.calls.append(f)
                # Strong surveyed energy is deliberately NOT a decodable LTE cell.
                return []
        stop=threading.Event()
        with tempfile.TemporaryDirectory() as directory:
            c=Config(data_dir=directory,scan_ranges='760000000:774000000',
                     warmup_seconds=0,timeout_seconds=1)
            backend=SurveyBackend()
            original=backend.scan
            def bounded(*a,**kw):
                result=original(*a,**kw)
                if len(backend.calls)>5:
                    stop.set()
                return result
            backend.scan=bounded
            storage=Storage(directory)
            try:
                report=Calibrator(c,backend,storage,stop).calibrate(backend.devices()[0])
                candidates=report['spectrum_survey']['candidates_hz']
                self.assertEqual(candidates[0],766500000)
                self.assertEqual(backend.calls[1],candidates[0])
                self.assertIsNone(report['recommended_ppm'])
                self.assertEqual(report['measurements'],[])
            finally:
                storage.db.close()

    def test_survey_failure_keeps_full_raster_fallback(self):
        stop=threading.Event()
        class FailedSurvey(FakeBackend):
            def __init__(self):
                self.calls=[]
            def survey(self,*a,**kw):
                raise RadioError('survey unavailable')
            def scan(self,serial,f,applied_ppm=0,warmup=0,timeout=None,search_ppm=None):
                self.calls.append(f)
                if len(self.calls)>15:
                    stop.set()
                return []
        with tempfile.TemporaryDirectory() as directory:
            c=Config(data_dir=directory,scan_ranges='780000000:781400000',warmup_seconds=0)
            backend=FailedSurvey()
            storage=Storage(directory)
            try:
                report=Calibrator(c,backend,storage,stop).calibrate(backend.devices()[0])
                self.assertEqual(report['spectrum_survey']['status'],'failed')
                self.assertEqual(set(backend.calls),set(c.frequencies()))
                self.assertIsNone(report['recommended_ppm'])
            finally:
                storage.db.close()

class HighErrorSpectrumTests(unittest.TestCase):
    def test_strong_candidate_gets_immediate_full_range_retry_at_38_ppm(self):
        from rtl_calibrate.spectrum import parse_power_csv
        class HighError(FakeBackend):
            error=38.08
            def __init__(self):
                self.calls=[]
            def survey(self,serial,frequencies,timeout):
                powers=[-80]*15+[-40]*10+[-80]*25
                return parse_power_csv('2026-12-10, 00:00:00, 766000000, 771000000, 100000, 100, '+', '.join(map(str,powers)))
            def scan(self,serial,f,applied_ppm=0,warmup=0,timeout=None,search_ppm=None):
                self.calls.append((f,search_ppm))
                if f!=768000000 or (search_ppm is not None and abs(self.error-applied_ppm)>search_ppm):
                    return []
                return super().scan(serial,f,applied_ppm,warmup,timeout,search_ppm)
        with tempfile.TemporaryDirectory() as directory:
            c=Config(data_dir=directory,scan_ranges='766000000:771000000',warmup_seconds=0,
                     measurement_seconds=0,min_samples=2,min_cells=1,min_carriers=1,timeout_seconds=5)
            backend=HighError()
            storage=Storage(directory)
            try:
                report=Calibrator(c,backend,storage,threading.Event()).calibrate(backend.devices()[0])
                self.assertEqual(report['status'],'verified')
                self.assertAlmostEqual(report['recommended_ppm'],38.08)
                # No unrelated raster scan may occur between the quick miss and
                # the full-range acquisition of the first surveyed candidate.
                self.assertEqual(backend.calls[1:3],[(768000000,10),(768000000,150)])
            finally:
                storage.db.close()

class RecoveryTests(unittest.TestCase):
    def test_resume_unfinished_receiver_uses_own_recent_frequency_and_error(self):
        class Resumed(FakeBackend):
            error=38.08
            def __init__(self):
                self.calls=[]
            def scan(self,serial,f,applied_ppm=0,warmup=0,timeout=None,search_ppm=None):
                self.calls.append((f,applied_ppm))
                return super().scan(serial,f,applied_ppm,warmup,timeout,search_ppm)
        with tempfile.TemporaryDirectory() as directory:
            storage=Storage(directory)
            try:
                storage.measurement('unfinished','123',dict(timestamp=time.time(),frequency_hz=950000000,
                    ppm=38.08,phase='measurement',accepted=True))
                storage.measurement('other','different-serial',dict(timestamp=time.time(),frequency_hz=780000000,
                    ppm=-80,phase='measurement',accepted=True))
                c=Config(data_dir=directory,scan_ranges='780000000,950000000',warmup_seconds=0,
                         measurement_seconds=0,min_samples=2,timeout_seconds=5)
                backend=Resumed()
                report=Calibrator(c,backend,storage,threading.Event()).calibrate(backend.devices()[0])
                self.assertEqual(backend.calls[0],(950000000,38))
                self.assertEqual(report['status'],'verified')
                self.assertAlmostEqual(report['recommended_ppm'],38.08)
            finally:
                storage.db.close()

    def test_lost_reference_resumes_discovery_and_finds_replacement(self):
        class Lost(FakeBackend):
            def __init__(self):
                self.count={}
                self.seen_replacement=False
            def scan(self,serial,f,applied_ppm=0,warmup=0,timeout=None,search_ppm=None):
                self.count[f]=self.count.get(f,0)+1
                if f==950000000 and self.count[f]>1:
                    return []
                if f==960000000:
                    self.seen_replacement=True
                return super().scan(serial,f,applied_ppm,warmup,timeout,search_ppm)
        with tempfile.TemporaryDirectory() as directory:
            storage=Storage(directory)
            try:
                c=Config(data_dir=directory,scan_ranges='780000000,950000000,960000000',warmup_seconds=0,
                         measurement_seconds=0,min_samples=2,timeout_seconds=5,max_reference_misses=1,
                         reference_max_age_seconds=.01)
                backend=Lost()
                # Expire the vanished cell while preserving newly decoded observations.
                events=[]
                report=Calibrator(c,backend,storage,threading.Event(),progress=events.append).calibrate(backend.devices()[0])
                self.assertTrue(backend.seen_replacement)
                self.assertEqual(report['status'],'verified')
            finally:
                storage.db.close()

    def test_verification_checks_absolute_estimate_consistency(self):
        class Changed(FakeBackend):
            error=1.05
            verifying=False
            def scan(self,serial,f,applied_ppm=0,warmup=0,timeout=None,search_ppm=None):
                rows=super().scan(serial,f,applied_ppm,warmup,timeout,search_ppm)
                if self.verifying and applied_ppm:
                    # This still decreases residual from 1.05 to 0.9 PPM and
                    # passes the old absolute-residual bound, but disagrees with
                    # the estimated oscillator by 0.85 PPM.
                    rows[0]['offset_hz']=predicted_offset(f,1.9,applied_ppm)
                return rows
        with tempfile.TemporaryDirectory() as directory:
            storage=Storage(directory)
            try:
                backend=Changed()
                def progress(state):
                    if state['stage']=='verification':
                        backend.verifying=True
                c=Config(data_dir=directory,scan_ranges='780000000,950000000',warmup_seconds=0,
                         measurement_seconds=0,min_samples=2,timeout_seconds=5)
                report=Calibrator(c,backend,storage,threading.Event(),progress=progress).calibrate(backend.devices()[0])
                self.assertEqual(report['status'],'verification_failed')
                self.assertIsNone(report['recommended_ppm'])
                self.assertFalse(all(r['consistent_with_estimate'] for r in report['verification']))
            finally:
                storage.db.close()
