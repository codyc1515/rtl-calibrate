import unittest
from rtl_calibrate.config import Config
from rtl_calibrate.math import oscillator_ppm, predicted_offset, round_ppm, estimate


def observation(ppm, t, f=780000000, pci=1):
    return dict(ppm=ppm,elapsed_s=t,frequency_hz=f,pci=pci,accepted=True)

class FrequencyTests(unittest.TestCase):
    def test_fast_crystal_is_positive_librtlsdr_correction(self):
        self.assertAlmostEqual(oscillator_ppm(780e6,-15600),20)
        self.assertAlmostEqual(oscillator_ppm(780e6,15600),-20)

    def test_upstream_crystal_factor_conversion(self):
        for offset in (-9600.2, 18000.3):
            c = 780e6/(780e6-offset)
            self.assertAlmostEqual(oscillator_ppm(780e6,offset),(1/c-1)*1e6,places=7)

    def test_actual_librtlsdr_clock_model(self):
        # Independent derivation from rtlsdr_get_xtal_freq: drivers receive
        # nominal_xtal*(1+correction*1e-6). Physical/assumed ratio sets LO.
        for error in (-100.25,-0.1,0,0.1,37.625,100):
            f=780e6
            nominal=28.8e6
            physical=nominal*(1+error*1e-6)
            for p in (0,round_ppm(error)):
                driver_xtal=nominal*(1+p*1e-6)
                physical_lo=f*physical/driver_xtal
                offset=f-physical_lo
                self.assertAlmostEqual(oscillator_ppm(f,offset,p),error,places=7)
                self.assertAlmostEqual(predicted_offset(f,error,p),offset,places=5)
            if abs(error)>=0.5:
                self.assertLess(abs(predicted_offset(f,error,round_ppm(error))),abs(predicted_offset(f,error)))
                self.assertGreater(abs(predicted_offset(f,error,-round_ppm(error))),abs(predicted_offset(f,error)))

    def test_fractional_and_rounding(self):
        self.assertAlmostEqual(oscillator_ppm(800e6,-1234.5678),1.54320975)
        for x,y in [(1.5,2),(-1.5,-2),(0.49,0),(-0.49,0)]:
            self.assertEqual(round_ppm(x),y)

class StatisticsTests(unittest.TestCase):
    def test_stable_diverse_cells(self):
        c=Config()
        rows=[observation(10+noise,t,f,pci) for f,pci in [(780000000,1),(950000000,2)]
              for t,noise in [(0,0),(20,.01),(40,-.01),(60,0),(80,0)]]
        r=estimate(rows,c)
        self.assertTrue(r['stable'])
        self.assertAlmostEqual(r['ppm'],10)
        self.assertGreaterEqual(r['uncertainty_ppm'],c.reference_floor_ppm)

    def test_single_carrier_cannot_claim_diversity(self):
        rows=[observation(10,t,pci=p) for p in (1,2) for t in range(0,100,20)]
        self.assertFalse(estimate(rows,Config())['stable'])

    def test_outlier_rejected_and_cells_balanced(self):
        rows=[observation(10,t) for t in range(0,100,20)]
        rows += [observation(10.1,t,950000000,2) for t in range(0,100,20)]
        rows += [observation(80,40,760000000,3)]
        r=estimate(rows,Config())
        self.assertEqual(r['cells'],2)
        self.assertAlmostEqual(r['ppm'],10.05)

    def test_drift_prevents_success(self):
        rows=[observation(10+t*.02,t,f,p) for f,p in [(780000000,1),(950000000,2)] for t in range(0,100,20)]
        self.assertFalse(estimate(rows,Config())['stable'])
        self.assertAlmostEqual(estimate(rows,Config())['drift_ppm_min'],1.2)

    def test_one_sample_has_no_false_precision(self):
        r=estimate([observation(10,0)],Config())
        self.assertFalse(r['stable'])
        self.assertEqual(r['uncertainty_ppm'],float('inf'))

class RecentStatisticsTests(unittest.TestCase):
    def test_early_thermal_drift_ages_out_of_stability_window(self):
        c=Config(measurement_seconds=60,stability_window_seconds=100)
        rows=[observation(30+t*.1,t,f,p) for f,p in [(780000000,1),(950000000,2)] for t in (0,20,40)]
        rows += [observation(38,t,f,p) for f,p in [(780000000,1),(950000000,2)] for t in (200,220,240,260,280)]
        result=estimate(rows,c,now=280)
        self.assertTrue(result['stable'])
        self.assertAlmostEqual(result['ppm'],38)

    def test_stale_cell_cannot_supply_reference_diversity(self):
        c=Config(measurement_seconds=0,min_samples=2,reference_max_age_seconds=30)
        rows=[observation(10,t,780000000,1) for t in (0,10)]
        rows += [observation(10,t,950000000,2) for t in (50,60)]
        r=estimate(rows,c,now=60)
        self.assertFalse(r['stable'])
        self.assertEqual(r['cells'],1)
        self.assertIn('carriers 1/2',r['blocked_by'])
        self.assertIsNone(estimate(rows,c,now=200))

    def test_one_frequently_sampled_cell_cannot_outvote_other_references(self):
        c=Config(measurement_seconds=0,min_samples=2)
        rows=[observation(38,t,780000000,1) for t in range(100)]
        rows += [observation(39,t,f,p) for f,p in [(950000000,2),(960000000,3)] for t in (80,90,99)]
        r=estimate(rows,c)
        self.assertAlmostEqual(r['ppm'],39)
        self.assertEqual(r['cells'],2)
        self.assertNotIn([780000000,1],r['inlier_keys'])
