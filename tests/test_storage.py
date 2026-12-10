import tempfile
import time
import unittest

from rtl_calibrate.storage import Storage


class HintStorageTests(unittest.TestCase):
    def test_hint_age_quality_phase_and_serial_are_enforced(self):
        with tempfile.TemporaryDirectory() as directory:
            storage=Storage(directory)
            try:
                for serial,age,phase,accepted,frequency,ppm in [
                    ('a',0,'measurement',True,780000000,38.1),
                    ('a',0,'measurement',True,780000000,38.0),
                    ('a',999,'measurement',True,950000000,40),
                    ('a',0,'verify_after',True,960000000,60),
                    ('a',0,'measurement',False,970000000,60),
                    ('b',0,'measurement',True,980000000,-80)]:
                    storage.measurement('partial',serial,dict(timestamp=time.time()-age,
                        phase=phase,accepted=accepted,frequency_hz=frequency,ppm=ppm))
                hints=storage.acquisition_hints('a',60)
                self.assertEqual(set(hints),{780000000})
                self.assertAlmostEqual(hints[780000000],38.05)
            finally:
                storage.db.close()
