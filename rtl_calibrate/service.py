from dataclasses import asdict
from datetime import datetime, timezone
import logging
import statistics as st
import time
import uuid

from .backend import RadioError
from .math import estimate, oscillator_ppm

log = logging.getLogger(__name__)

class Calibrator:
    def __init__(self, config, backend, storage, stop, heartbeat=lambda: None):
        self.c, self.backend, self.storage, self.stop = config, backend, storage, stop
        self.heartbeat = heartbeat

    def calibrate(self, device):
        c = self.c
        serial = device['serial']
        started = time.monotonic()
        deadline = started + c.warmup_seconds + c.timeout_seconds
        run_id = str(uuid.uuid4())
        previous = self.storage.previous(serial)
        rows, verification = [], []
        result = None
        status, reason = 'timeout', 'Stability or reference diversity threshold not reached'
        frequencies = c.frequencies()
        known = []
        warmed = False
        stable_rounds = 0
        scan_index = 0
        last_progress = started

        def capture(f, correction=0, phase='measurement', warmup=0):
            self.heartbeat()
            remaining = deadline-time.monotonic()
            if remaining <= 0 or self.stop.is_set():
                return []
            samples = self.backend.scan(serial,f,correction,warmup,
                         timeout=min(remaining,c.scan_timeout_seconds+warmup))
            for r in samples:
                r['elapsed_s'] = time.monotonic()-started
                r['phase'] = phase
                r['ppm'] = oscillator_ppm(f,r['offset_hz'],correction)
                r['accepted'] = (r.get('mib_crc_ok') is True
                    and r['detection_margin_db']>=c.min_margin_db
                    and abs(r['ppm'])<=c.max_error_ppm)
                r['rejection_reason'] = None if r['accepted'] else 'quality_or_error_limit'
                self.storage.measurement(run_id,serial,r)
            return samples

        try:
            log.info('Warming %s for %.0fs with active USB sampling',serial,c.warmup_seconds)
            # Backend opens/tunes/streams for warmup before doing any measurement.
            first = capture(frequencies[0],phase='warmup',warmup=c.warmup_seconds)
            warmed = True
            for r in first:
                if r['accepted']:
                    known.append(r['frequency_hz'])
            while time.monotonic()<deadline and not self.stop.is_set():
                # Alternate discovery and revisits. New carriers remain discoverable
                # while known cells accumulate observations across elapsed time.
                discovery = scan_index < len(frequencies)
                todo = ([frequencies[scan_index]] if discovery else []) + list(dict.fromkeys(known))
                if discovery:
                    scan_index += 1
                if not todo:
                    scan_index = 0
                    continue
                for f in dict.fromkeys(todo):
                    batch = capture(f)
                    rows.extend(batch)
                    if any(r['accepted'] for r in batch) and f not in known:
                        known.append(f)
                result = estimate(rows,c)
                if time.monotonic()-last_progress >= 30:
                    log.info('%s: searched %d/%d raster points; %d known carriers, %d observations; candidate=%s',
                             serial,scan_index,len(frequencies),len(known),len(rows),result)
                    last_progress=time.monotonic()
                stable_rounds = stable_rounds+1 if result and result['stable'] else 0
                if stable_rounds >= 3:
                    # Pair raw and corrected observations of the SAME cells. The
                    # integer API is exercised, not CellSearch's separate -c factor.
                    keys = {tuple(k) for k in result['inlier_keys']}
                    before, after = {}, {}
                    for phase,p,output in [('verify_before',0,before),
                                           ('verify_after',result['integer_ppm'],after)]:
                        for _ in range(3):
                            for f in dict.fromkeys(k[0] for k in keys):
                                for r in capture(f,p,phase):
                                    if r['accepted'] and (f,r['pci']) in keys:
                                        output.setdefault((f,r['pci']),[]).append(r['offset_hz']/f*1e6)
                    for key in keys & before.keys() & after.keys():
                        b, a = before[key], after[key]
                        if len(b)<3 or len(a)<3:
                            continue
                        raw, corrected = st.median(b), st.median(a)
                        # Near-zero integer correction cannot demonstrate reduction;
                        # report equivalence explicitly instead of claiming a sign test.
                        passed = (abs(corrected) < abs(raw)
                                  and abs(corrected)<=0.5+c.target_ppm)
                        equivalent = (result['integer_ppm']==0 and abs(raw)<=c.target_ppm
                                      and abs(corrected)<=c.target_ppm)
                        verification.append(dict(frequency_hz=key[0],pci=key[1],
                            before_residual_ppm=raw,after_residual_ppm=corrected,
                            passed=passed,equivalent=equivalent))
                    enough = (len(verification)>=c.min_cells and
                              len({r['frequency_hz'] for r in verification})>=c.min_carriers)
                    if enough and all(r['passed'] or r['equivalent'] for r in verification):
                        status = 'verified'
                        reason = 'Measured integer correction reduces RF error' if result['integer_ppm'] else 'Already within tolerance; zero correction verified, sign not exercised'
                    else:
                        status,reason = 'verification_failed','Matched-cell RF verification did not establish improvement'
                    break
            if self.stop.is_set():
                status,reason = 'interrupted','Shutdown requested'
        except RadioError as e:
            status,reason = ('interrupted' if self.stop.is_set() else 'device_error'),str(e)
            log.error('%s: %s',serial,e)
        # Mark final statistical outliers in the report (raw observations remain immutable).
        if result:
            for r in rows:
                if r['accepted'] and abs(r['ppm']-result['ppm'])>result['outlier_cutoff_ppm']:
                    r['accepted'],r['rejection_reason'] = False,'statistical_outlier'
        now = time.time()
        report = dict(schema_version=1,id=run_id,device=device,timestamp=now,
            timestamp_utc=datetime.fromtimestamp(now,timezone.utc).isoformat(),
            duration_seconds=time.monotonic()-started,warmup_completed=warmed,
            status=status,reason=reason,method='LTE PSS/SSS + CRC-valid PBCH/MIB',
            estimate=result,verification=verification,measurements=rows,
            recommended_ppm=result['ppm'] if result and status=='verified' else None,
            integer_ppm=result['integer_ppm'] if result and status=='verified' else None,
            confidence='conditional RF agreement' if status=='verified' else 'insufficient',
            uncertainty_description='Conservative repeatability envelope, not a certified 95% interval; common transmitter/tuner bias may exceed it',
            independence='Carrier + PCI distinguish cells, not physical sites or independent clocks',
            historical_change_ppm=(result['ppm']-previous['estimate']['ppm']) if result and previous else None,
            config=asdict(c))
        return self.storage.save(report)
