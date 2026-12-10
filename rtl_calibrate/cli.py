import argparse
from dataclasses import asdict
import fcntl
import json
import logging
import os
from pathlib import Path
import signal
import sys
import threading
import time

from .backend import Backend, RadioError
from .config import Config
from .service import Calibrator
from .storage import Storage

log = logging.getLogger(__name__)

def main(argv=None):
    parser = argparse.ArgumentParser(description='Receive-only LTE RTL-SDR calibration')
    parser.add_argument('command',choices=['once','daemon','devices','health','config'],nargs='?',default='daemon')
    args = parser.parse_args(argv)
    logging.basicConfig(level=os.getenv('LOG_LEVEL','INFO'),format='%(asctime)s %(levelname)s %(message)s',stream=sys.stderr)
    try:
        c = Config.from_env()
        if args.command=='config':
            print(json.dumps(asdict(c),indent=2))
            return 0
        health = Path(c.data_dir)/'health.json'
        if args.command=='health':
            try:
                state = json.loads(health.read_text())
                os.kill(state['pid'],0)
                return 0 if time.time()-state['timestamp']<30 else 1
            except (OSError,ValueError,KeyError):
                return 1
        backend = Backend(c)
        if args.command=='devices':
            print(json.dumps(backend.devices(),indent=2))
            return 0
        if not c.scan_ranges:
            from .config import BANDS
            clipped=[b for b in c.bands.split(',') if BANDS[int(b)][1]>c.max_frequency_hz]
            if clipped:
                log.warning('Bands %s exceed MAX_FREQUENCY_HZ=%d and are partially/fully skipped',','.join(clipped),c.max_frequency_hz)
        storage = Storage(c.data_dir)
        lock = open(Path(c.data_dir)/'service.lock','w')
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise RadioError('Another calibration service owns this history directory') from None
        stop = threading.Event()
        for sig in (signal.SIGTERM,signal.SIGINT):
            signal.signal(sig,lambda *_:stop.set())
        backend.stop = stop
        def pulse():
            while not stop.is_set():
                temp = health.with_suffix('.tmp')
                temp.write_text(json.dumps(dict(pid=os.getpid(),timestamp=time.time())))
                temp.replace(health)
                stop.wait(5)
        thread = threading.Thread(target=pulse,daemon=True)
        thread.start()
        due = {}
        exit_code = 0
        try:
            while not stop.is_set():
                devices = backend.devices()
                present = {d['serial'] for d in devices}
                # Removal invalidates schedule so a reconnect always warms/recalibrates.
                due = {k:v for k,v in due.items() if k in present}
                if not devices:
                    log.warning('No unambiguous selected receivers available; waiting for USB reconnect')
                    if args.command=='once':
                        return 2
                for device in devices:
                    if stop.is_set():
                        break
                    serial = device['serial']
                    if time.monotonic()<due.get(serial,0):
                        continue
                    report = Calibrator(c,backend,storage,stop).calibrate(device)
                    print(json.dumps(report,allow_nan=False),flush=True)
                    e = report['estimate']
                    log.info('%s (%s): %s; correction=%s ppm, integer=%s, uncertainty=%s ppm, drift=%s ppm/min; %s',
                        device['model'],serial,report['status'],report['recommended_ppm'],
                        report['integer_ppm'],e['uncertainty_ppm'] if e else None,
                        e['drift_ppm_min'] if e else None,report['reason'])
                    for r in report['measurements']:
                        log.info('  cell PCI=%d %.4f MHz offset=%+.3f Hz error=%+.6f ppm margin=%.2f dB accepted=%s',
                            r['pci'],r['frequency_hz']/1e6,r['offset_hz'],r['ppm'],r['detection_margin_db'],r['accepted'])
                    exit_code = max(exit_code,0 if report['status']=='verified' else 1)
                    due[serial] = time.monotonic()+(c.interval_seconds if report['status']=='verified' else c.poll_seconds)
                if args.command=='once':
                    return exit_code
                stop.wait(c.poll_seconds)
        finally:
            stop.set()
            thread.join(timeout=6)
            health.unlink(missing_ok=True)
            storage.db.close()
            lock.close()
        return exit_code
    except (ValueError,RadioError,OSError) as e:
        log.error('%s',e)
        return 2

if __name__=='__main__':
    sys.exit(main())
