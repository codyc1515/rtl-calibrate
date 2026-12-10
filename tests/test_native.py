"""Replay real upstream LTE IQ in container builds, without any USB hardware."""
import json
import math
from pathlib import Path
import subprocess
import unittest

BINARY = Path('/usr/local/bin/CellSearch')
FIXTURE = Path('/usr/local/share/rtl-calibrate/lte-source/test')

@unittest.skipUnless(BINARY.is_file() and (FIXTURE/'capbuf_0000.it').is_file(),
                     'Native LTE replay requires the Docker test image')
class NativeReplay(unittest.TestCase):
    def test_crc_valid_cell_from_recorded_iq(self):
        result = subprocess.run([str(BINARY),'-s','739000000','-l','-d',str(FIXTURE)],
                                capture_output=True,text=True,timeout=240)
        self.assertEqual(result.returncode,0,result.stderr)
        rows=[json.loads(line.removeprefix('RTL_CAL_CELL ')) for line in result.stdout.splitlines()
              if line.startswith('RTL_CAL_CELL ')]
        self.assertTrue(any(r['pci']==271 for r in rows),result.stdout)
        for row in rows:
            self.assertTrue(row['mib_crc_ok'])
            self.assertEqual(row['frequency_hz'],739000000)
            self.assertTrue(math.isfinite(row['offset_hz']))
            self.assertGreaterEqual(row['detection_margin_db'],0)

    def test_persistent_protocol_decodes_two_requests_in_one_process(self):
        import os
        import shutil
        import tempfile
        from rtl_calibrate.session import ScannerSession
        baseline=subprocess.run([str(BINARY),'-s','739000000','-l','-d',str(FIXTURE)],
                                capture_output=True,text=True,timeout=240)
        expected={r['pci']:r['offset_hz'] for line in baseline.stdout.splitlines()
                  if line.startswith('RTL_CAL_CELL ') for r in [json.loads(line.removeprefix('RTL_CAL_CELL '))]}
        self.assertIn(271,expected)
        with tempfile.TemporaryDirectory() as directory:
            for index in range(2):
                shutil.copyfile(FIXTURE/'capbuf_0000.it',Path(directory)/f'capbuf_{index:04d}.it')
            session=ScannerSession([str(BINARY),'-s','739000000','-l','-d',directory,'-b'],os.environ)
            try:
                pid=session.child.pid
                for _ in range(2):
                    output=session.request(739000000,0,120,240)
                    rows=[json.loads(line.removeprefix('RTL_CAL_CELL ')) for line in output.splitlines()]
                    self.assertTrue(any(r['pci']==271 and r['mib_crc_ok'] for r in rows),output)
                    self.assertAlmostEqual(next(r['offset_hz'] for r in rows if r['pci']==271),expected[271],places=3)
                    self.assertEqual(session.child.pid,pid)
            finally:
                session.close()
