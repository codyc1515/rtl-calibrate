import json
import subprocess
import unittest
from unittest.mock import patch

from rtl_calibrate.backend import Backend, RadioError
from rtl_calibrate.config import Config

class BackendContractTests(unittest.TestCase):
    def setUp(self):
        self.backend=Backend.__new__(Backend)
        self.backend.config=Config(persistent_backend=0)
        import threading
        self.backend._sessions={}
        self.backend._session_lock=threading.Lock()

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

    def test_survey_uses_serial_single_shot_and_verifies_identity(self):
        import time
        row='2026-12-10, 00:00:00, 780000000, 781400000, 100000, 100, '+', '.join(['-50']*14)
        result=subprocess.CompletedProcess([],0,row,'Found 2 device(s):\n  0:  Realtek, SDR, SN: 1090\n  1:  Realtek, SDR, SN: other\nUsing device 0: Generic RTL2832U OEM\n')
        with patch.object(self.backend,'_survey_selector',return_value='1090'):
            with patch.object(self.backend,'run',return_value=result) as run:
                bins=self.backend.survey('1090',list(range(780000000,781400001,100000)),30)
                self.assertTrue(bins)
                cmd=run.call_args.args[0]
                self.assertEqual(cmd[cmd.index('-d')+1],'1090')
                self.assertIn('-1',cmd)
                self.assertNotIn('-T',cmd)

    def test_survey_discards_wrong_receiver_output(self):
        row='2026-12-10, 00:00:00, 780000000, 781400000, 100000, 100, '+', '.join(['-50']*14)
        result=subprocess.CompletedProcess([],0,row,'  0:  Realtek, SDR, SN: other\nUsing device 0: Generic SDR\n')
        with patch.object(self.backend,'_survey_selector',return_value='1090'):
            with patch.object(self.backend,'run',return_value=result):
                with self.assertRaisesRegex(RadioError,'identity'):
                    self.backend.survey('1090',list(range(780000000,781400001,100000)),30)

    def test_ambiguous_numeric_serial_cannot_select_another_receiver(self):
        from unittest.mock import Mock
        self.backend.lib=Mock()
        self.backend.lib.rtlsdr_get_device_count.return_value=2
        self.backend.lib.rtlsdr_get_index_by_serial.return_value=0
        with patch.object(self.backend,'devices',return_value=[dict(serial='00000001')]):
            with self.assertRaisesRegex(RadioError,'aliases'):
                self.backend._survey_selector('00000001')

    def test_persistent_scan_reuses_session_and_survey_releases_it(self):
        from unittest.mock import Mock
        self.backend.config.persistent_backend=1
        session=Mock()
        session.request.return_value='RTL_CAL_CELL '+json.dumps(self.row())
        with patch('rtl_calibrate.backend.ScannerSession',return_value=session) as factory:
            self.backend.scan('1090',780000000,search_ppm=10)
            self.backend.scan('1090',780000000,38,search_ppm=10)
            self.assertEqual(factory.call_count,1)
            self.assertEqual(session.request.call_count,2)
            self.backend.close_device('1090')
            session.close.assert_called_once()
            self.assertNotIn('1090',self.backend._sessions)
