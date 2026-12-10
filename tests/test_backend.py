import json
import subprocess
import unittest
from unittest.mock import patch

from rtl_calibrate.backend import Backend, RadioError
from rtl_calibrate.config import Config

class BackendContractTests(unittest.TestCase):
    def setUp(self):
        self.backend=Backend.__new__(Backend)
        self.backend.config=Config()

    def output(self,row):
        return subprocess.CompletedProcess([],0,'noise\nRTL_CAL_CELL '+json.dumps(row)+'\n','')

    def row(self):
        return dict(schema=1,frequency_hz=780000000,pci=12,offset_hz=-9000.125,
                    pss_power_db=-12,detection_margin_db=6.5,mib_crc_ok=True)

    def test_precise_structured_output_and_serial_selection(self):
        with patch.object(self.backend,'run',return_value=self.output(self.row())) as run:
            rows=self.backend.scan('serial-2',780000000,12)
            self.assertEqual(rows[0]['offset_hz'],-9000.125)
            env=run.call_args.kwargs['env']
            self.assertEqual(env['RTL_SERIAL'],'serial-2')
            self.assertEqual(env['RTL_APPLIED_PPM'],'12')
            self.assertNotIn('-c',run.call_args.args[0])

    def test_nonfinite_or_wrong_frequency_is_rejected(self):
        for key,value in [('offset_hz',float('nan')),('frequency_hz',781000000),('pci',504)]:
            row=self.row()
            row[key]=value
            with patch.object(self.backend,'run',return_value=self.output(row)):
                with self.assertRaises(RadioError):
                    self.backend.scan('123',780000000)

    def test_subprocess_timeout(self):
        with patch.object(self.backend,'run',side_effect=subprocess.TimeoutExpired('CellSearch',30)):
            with self.assertRaises(RadioError):
                self.backend.scan('123',780000000)

    def test_shutdown_terminates_child(self):
        import threading
        import sys
        self.backend.stop=threading.Event()
        self.backend.stop.set()
        with self.assertRaisesRegex(RadioError,'Shutdown'):
            self.backend.run([sys.executable,'-c','import time; time.sleep(30)'],env=None,timeout=30)

    def test_native_child_deadline(self):
        import sys
        with self.assertRaises(subprocess.TimeoutExpired):
            self.backend.run([sys.executable,'-c','import time; time.sleep(30)'],env=None,timeout=.03)

    def test_search_range_is_independent_of_error_acceptance_limit(self):
        with patch.object(self.backend,'run',return_value=self.output(self.row())) as run:
            self.backend.scan('123',780000000,search_ppm=10)
            cmd=run.call_args.args[0]
            self.assertEqual(cmd[cmd.index('-p')+1],'10')
            self.assertEqual(self.backend.config.max_error_ppm,150)
