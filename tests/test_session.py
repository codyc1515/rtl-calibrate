import os
import subprocess
import sys
import threading
import unittest

from rtl_calibrate.session import ScannerSession, SessionError


HELPER = """
import sys
print('RTL_CAL_READY 1',flush=True)
for command in sys.stdin:
    frequency,correction,uncertainty=command.split()
    print('RTL_CAL_CELL '+frequency,flush=True)
    print('RTL_CAL_DONE 1',flush=True)
"""


class SessionTests(unittest.TestCase):
    def start(self,script=HELPER,stop=None):
        session=ScannerSession([sys.executable,'-u','-c',script],os.environ,stop)
        self.addCleanup(session.close)
        return session

    def test_reuses_child_and_frames_responses(self):
        session=self.start()
        pid=session.child.pid
        self.assertEqual(session.request(780000000,0,10,2),'RTL_CAL_CELL 780000000')
        self.assertEqual(session.request(950000000,38,10,2),'RTL_CAL_CELL 950000000')
        self.assertEqual(session.child.pid,pid)

    def test_startup_timeout_reaps_child(self):
        session=self.start('import time; time.sleep(30)')
        with self.assertRaisesRegex(SessionError,'timed out'):
            session.request(780000000,0,10,.03)
        self.assertIsNone(session.child)

    def test_shutdown_reaps_child(self):
        stop=threading.Event()
        session=self.start(stop=stop)
        stop.set()
        with self.assertRaisesRegex(SessionError,'Shutdown'):
            session.request(780000000,0,10,2)
        self.assertIsNone(session.child)

    def test_child_crash_has_diagnostic(self):
        session=self.start("import sys; print('USB lost',file=sys.stderr); sys.exit(7)")
        with self.assertRaisesRegex(SessionError,'USB lost'):
            session.request(780000000,0,10,2)
        self.assertIsNone(session.child)

    def test_unknown_protocol_cannot_be_accepted(self):
        session=self.start("import time; print('RTL_CAL_READY 0',flush=True); time.sleep(30)")
        with self.assertRaisesRegex(SessionError,'timed out'):
            session.request(780000000,0,10,.05)
