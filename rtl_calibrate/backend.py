"""Bounded subprocess isolation keeps USB loss from hanging the supervisor."""
import ctypes as C
import ctypes.util
import json
import logging
import math
import os
import subprocess
import time

log = logging.getLogger(__name__)

class RadioError(RuntimeError):
    pass

class Backend:
    def __init__(self, config):
        self.config = config
        path = ctypes.util.find_library('rtlsdr')
        if not path:
            raise RadioError('librtlsdr not found')
        self.lib = C.CDLL(path)
        self.lib.rtlsdr_get_device_count.restype = C.c_uint32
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

    def scan(self, serial, frequency, applied_ppm=0, warmup=0, timeout=None, search_ppm=None):
        env = dict(os.environ, RTL_SERIAL=serial, RTL_APPLIED_PPM=str(applied_ppm),
                   RTL_WARMUP_SECONDS=str(warmup), OMP_NUM_THREADS='1', OPENBLAS_NUM_THREADS='1')
        uncertainty = self.config.max_error_ppm if search_ppm is None else search_ppm
        cmd = [self.config.cellsearch, '-s', str(frequency), '-p', str(uncertainty)]
        try:
            result = self.run(cmd, env=env, timeout=timeout or self.config.scan_timeout_seconds)
        except (subprocess.TimeoutExpired, OSError) as e:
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
