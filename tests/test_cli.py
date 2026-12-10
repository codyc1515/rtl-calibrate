import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from rtl_calibrate.cli import main
from rtl_calibrate.storage import Storage


class ReportingCommandsTests(unittest.TestCase):
    def test_status_does_not_open_a_receiver(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory)/'status.json').write_text(json.dumps(dict(timestamp=time.time(),
                devices={'a':dict(stage='measuring',waiting_for=['carriers 1/2'])})))
            with patch.dict(os.environ,{'DATA_DIR':directory}):
                with patch('rtl_calibrate.cli.Backend') as backend:
                    output=io.StringIO()
                    with contextlib.redirect_stdout(output):
                        self.assertEqual(main(['status']),0)
                    backend.assert_not_called()
                    state=json.loads(output.getvalue())
                    self.assertFalse(state['stale'])
                    self.assertEqual(state['devices']['a']['waiting_for'],['carriers 1/2'])

    def test_results_reads_saved_reports_without_usb(self):
        with tempfile.TemporaryDirectory() as directory:
            storage=Storage(directory)
            storage.save(dict(id='test-run',device=dict(serial='a',model='test'),
                              timestamp=time.time(),status='timeout',reason='carriers 1/2',estimate=None))
            storage.db.close()
            with patch.dict(os.environ,{'DATA_DIR':directory}):
                with patch('rtl_calibrate.cli.Backend') as backend:
                    output=io.StringIO()
                    with contextlib.redirect_stdout(output):
                        self.assertEqual(main(['results']),0)
                    backend.assert_not_called()
                    reports=json.loads(output.getvalue())
                    self.assertEqual(reports[0]['status'],'timeout')
                    self.assertTrue(reports[0]['report_file'].endswith('test-run.json'))
