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
