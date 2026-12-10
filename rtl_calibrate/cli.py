import argparse
from dataclasses import asdict
import fcntl
import json
import logging
import os
from pathlib import Path
import signal
import sqlite3
import sys
import threading
import time

from .backend import Backend, RadioError
from .config import Config
from .scheduler import DeviceScheduler
from .storage import Storage, clean

log = logging.getLogger(__name__)

def main(argv=None):
    parser = argparse.ArgumentParser(description='Receive-only LTE RTL-SDR calibration')
    parser.add_argument('command',choices=['once','daemon','devices','health','config','status','results'],nargs='?',default='daemon')
    parser.add_argument('--version',action='version',version='rtl-calibrate '+os.getenv('APP_REVISION','source'))
    parser.add_argument('--full',action='store_true',help='include full saved reports with results')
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
        if args.command=='status':
            state=json.loads((Path(c.data_dir)/'status.json').read_text())
            state['stale']=time.time()-state['timestamp']>30
            print(json.dumps(state,indent=2,allow_nan=False))
            return 0 if not state['stale'] else 1
        if args.command=='results':
            reader=Storage(c.data_dir)
            try:
                reports=reader.latest_reports()
                if not args.full:
                    reports=[dict(device=r['device'],status=r['status'],timestamp_utc=r.get('timestamp_utc'),
                        recommended_ppm=r.get('recommended_ppm'),integer_ppm=r.get('integer_ppm'),
                        candidate=r.get('estimate'),reason=r.get('reason'),
                        report_file=str(Path(c.data_dir)/(r['id']+'.json'))) for r in reports]
                print(json.dumps(reports,indent=2,allow_nan=False))
            finally:
                reader.db.close()
            return 0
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
            lock.close()
            storage.db.close()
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
        scheduler = DeviceScheduler(c, backend, stop)
        once_devices = backend.devices() if args.command=='once' else None
        remaining = {d['serial'] for d in once_devices} if once_devices is not None else None
        log.info('rtl-calibrate revision %s; persistent scanner=%s; up to %d receivers concurrently',
                 os.getenv('APP_REVISION','source'),bool(c.persistent_backend),c.max_parallel_devices)
        exit_code = 0
        cached_devices = []
        next_discovery = 0
        try:
            while not stop.is_set():
                if once_devices is None:
                    if time.monotonic() >= next_discovery:
                        cached_devices = backend.devices()
                        next_discovery = time.monotonic() + c.poll_seconds
                        if not cached_devices:
                            log.warning('No unambiguous selected receivers available; waiting for USB reconnect')
                    devices = cached_devices
                else:
                    devices = [d for d in once_devices if d['serial'] in remaining]
                if remaining is not None and not once_devices:
                    log.warning('No unambiguous selected receivers available')
                    return 2
                scheduler.submit(devices)
                for report in scheduler.collect():
                    serial = report['device']['serial']
                    device = report['device']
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
                    if remaining is not None:
                        remaining.discard(serial)
                status_path=Path(c.data_dir)/'status.json'
                temp_status=status_path.with_suffix('.tmp')
                temp_status.write_text(json.dumps(clean(dict(timestamp=time.time(),pid=os.getpid(),
                    build_revision=os.getenv('APP_REVISION','source'),devices=scheduler.snapshot())),allow_nan=False))
                temp_status.replace(status_path)
                if remaining is not None and not remaining and not scheduler.active:
                    return exit_code
                stop.wait(min(1, c.poll_seconds))
        finally:
            stop.set()
            scheduler.close()
            thread.join(timeout=6)
            health.unlink(missing_ok=True)
            storage.db.close()
            lock.close()
        return exit_code
    except (ValueError,RadioError,OSError,sqlite3.Error) as e:
        log.error('%s',e)
        return 2

if __name__=='__main__':
    sys.exit(main())
