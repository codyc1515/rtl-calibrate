"""Bounded subprocess isolation keeps USB loss from hanging the supervisor."""
import ctypes as C
import ctypes.util
import json
import logging
import math
import os
import re
import subprocess
import time
import threading

from .spectrum import contiguous_ranges, parse_power_csv
from .session import ScannerSession, SessionError

log = logging.getLogger(__name__)

class RadioError(RuntimeError):
    pass

class Backend:
    def __init__(self, config):
        self.config = config
        self._sessions = {}
        self._session_lock = threading.Lock()
        path = ctypes.util.find_library('rtlsdr')
        if not path:
            raise RadioError('librtlsdr not found')
        self.lib = C.CDLL(path)
        self.lib.rtlsdr_get_device_count.restype = C.c_uint32
        self.lib.rtlsdr_get_index_by_serial.argtypes = [C.c_char_p]
        self.lib.rtlsdr_get_index_by_serial.restype = C.c_int
        self.lib.rtlsdr_get_device_usb_strings.argtypes = [C.c_uint32, C.c_void_p, C.c_void_p, C.c_void_p]

    def devices(self):
        devices = []
        for index in range(self.lib.rtlsdr_get_device_count()):
            fields = [C.create_string_buffer(256) for _ in range(3)]
            if self.lib.rtlsdr_get_device_usb_strings(index, *fields) < 0:
                continue
            vendor, model, serial = [x.value.decode(errors='replace') for x in fields]
            devices.append(dict(vendor=vendor, model=model, serial=serial))
        counts = {d['serial']: sum(x['serial']==d['serial'] for x in devices) for d in devices}
        for serial, count in counts.items():
            if not serial or count>1:
                log.error('Refusing ambiguous USB serial %r; assign unique serials with rtl_eeprom', serial)
        selected = set(self.config.serials.split(',')) if self.config.serials else None
        return [d for d in devices if d['serial'] and counts[d['serial']]==1
                and (selected is None or d['serial'] in selected)]

    def run(self, cmd, env, timeout):
        """Drain pipes while polling for shutdown; always reap the native child."""
        stop = getattr(self, 'stop', None)
        deadline = time.monotonic()+timeout
        with subprocess.Popen(cmd,env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True) as child:
            try:
                while True:
                    if stop is not None and stop.is_set():
                        raise RadioError('Shutdown requested')
                    remaining=deadline-time.monotonic()
                    if remaining<=0:
                        raise subprocess.TimeoutExpired(cmd,timeout)
                    try:
                        stdout,stderr=child.communicate(timeout=min(1,remaining))
                        return subprocess.CompletedProcess(cmd,child.returncode,stdout,stderr)
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.communicate(timeout=2)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.communicate()

    def close_device(self, serial):
        with self._session_lock:
            session=self._sessions.pop(serial,None)
        if session is not None:
            session.close()

    def _survey_selector(self, serial):
        # rtl_power interprets small numeric strings as indices BEFORE serials.
        # Skip this optional survey if that would select a different receiver.
        if serial not in {d['serial'] for d in self.devices()}:
            raise RadioError('Survey receiver is absent or has an ambiguous serial')
        expected = self.lib.rtlsdr_get_index_by_serial(serial.encode())
        if expected < 0:
            raise RadioError('Survey receiver disappeared')
        if re.fullmatch(r'[+-]?(?:0[xX][0-9a-fA-F]+|0[0-7]*|[1-9][0-9]*)',serial):
            unsigned=serial.lstrip('+-')
            base=16 if unsigned.lower().startswith('0x') else (8 if unsigned.startswith('0') else 10)
            numeric=int(serial,base)
            if 0<=numeric<self.lib.rtlsdr_get_device_count() and numeric!=expected:
                raise RadioError('Numeric serial aliases another rtl_power device index; retaining LTE raster fallback')
        return serial

    def survey(self, serial, frequencies, timeout):
        self.close_device(serial)  # rtl_power needs exclusive access to this receiver.
        selector = self._survey_selector(serial)
        deadline = time.monotonic()+timeout
        bins = []
        for low,high in contiguous_ranges(frequencies):
            if high-low<1000000:
                continue
            remaining=deadline-time.monotonic()
            if remaining<=0:
                raise RadioError('Spectrum survey timed out')
            cmd=[self.config.rtl_power,'-d',selector,'-f',f'{low}:{high+100000}:100000',
                 '-i',str(self.config.survey_seconds),'-1','-c','20%']
            if self.config.survey_gain!='auto':
                cmd+=['-g',self.config.survey_gain]
            cmd+=['-']
            try:
                result=self.run(cmd,env=dict(os.environ,LC_ALL='C'),timeout=remaining)
                if result.returncode:
                    raise RadioError(f'rtl_power exited {result.returncode}: {result.stderr[-500:]}')
                selected=re.search(r'^Using device (\d+):',result.stderr,re.M)
                identities=re.findall(r'^\s*(\d+):.*?SN: (.*?)\s*$',result.stderr,re.M)
                matches=[i for i,s in identities if s==serial]
                if selected is None or len(matches)!=1 or selected.group(1)!=matches[0]:
                    raise RadioError('Could not verify spectrum survey receiver identity')
                bins.extend(parse_power_csv(result.stdout))
            except (OSError,subprocess.TimeoutExpired,ValueError) as e:
                raise RadioError(f'Spectrum survey failed: {e}') from e
        return bins

    def scan(self, serial, frequency, applied_ppm=0, warmup=0, timeout=None, search_ppm=None):
        env = dict(os.environ, RTL_SERIAL=serial, RTL_APPLIED_PPM=str(applied_ppm),
                   RTL_WARMUP_SECONDS=str(warmup), RTL_CAL_SERVER='0', RTL_TUNE_SETTLE_SECONDS=str(self.config.tune_settle_seconds), OMP_NUM_THREADS='1', OPENBLAS_NUM_THREADS='1')
        uncertainty = self.config.max_error_ppm if search_ppm is None else search_ppm
        cmd = [self.config.cellsearch, '-s', str(frequency), '-p', str(uncertainty)]
        try:
            if self.config.persistent_backend:
                with self._session_lock:
                    if serial not in self._sessions:
                        self._sessions[serial]=ScannerSession(cmd+['-b'],env,getattr(self,'stop',None))
                    session=self._sessions[serial]
                stdout=session.request(frequency,applied_ppm,uncertainty,
                                       timeout or self.config.scan_timeout_seconds)
                result=subprocess.CompletedProcess(cmd,0,stdout,'')
            else:
                result = self.run(cmd, env=env, timeout=timeout or self.config.scan_timeout_seconds)
        except (subprocess.TimeoutExpired, OSError, SessionError) as e:
            if self.config.persistent_backend:
                self.close_device(serial)
            raise RadioError(f'CellSearch failed at {frequency}: {e}') from e
        if result.returncode:
            raise RadioError(f'CellSearch exit {result.returncode}: {result.stderr[-1000:]}')
        rows = []
        for line in result.stdout.splitlines():
            if not line.startswith('RTL_CAL_CELL '):
                continue
            try:
                r = json.loads(line[len('RTL_CAL_CELL '):])
                if r['schema'] != 1 or r['frequency_hz'] != frequency:
                    raise ValueError('backend schema/frequency mismatch')
                if not isinstance(r['pci'],int) or not 0<=r['pci']<=503:
                    raise ValueError('Invalid PCI')
                for k in ('offset_hz','pss_power_db','detection_margin_db'):
                    if not math.isfinite(r[k]):
                        raise ValueError(f'nonfinite {k}')
                r.update(timestamp=time.time(), applied_ppm=applied_ppm, search_ppm=uncertainty)
                rows.append(r)
            except (KeyError, TypeError, ValueError) as e:
                raise RadioError(f'Invalid backend measurement: {e}') from e
        return rows
