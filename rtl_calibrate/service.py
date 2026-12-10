from dataclasses import asdict
from datetime import datetime, timezone
import logging
import os
import statistics as st
import time
import uuid

from .backend import RadioError
from .math import estimate, oscillator_ppm, round_ppm
from .spectrum import contiguous_ranges, rank_candidates

log = logging.getLogger(__name__)

class Calibrator:
    def __init__(self, config, backend, storage, stop, heartbeat=lambda: None, hints=None, progress=None):
        self.c, self.backend, self.storage, self.stop = config, backend, storage, stop
        self.heartbeat = heartbeat
        self.hints = hints
        self.progress = progress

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
        known = {}
        cells = set()
        misses = {}
        allowed = set(frequencies)
        # Prioritize common raster subsets, retaining every 100 kHz point.
        if c.scan_ranges:
            ordered = frequencies
        else:
            groups, group = [], []
            for f in frequencies:
                if group and f != group[-1] + 100000:
                    groups.append(group)
                    group = []
                group.append(f)
            if group:
                groups.append(group)
            def priority(f):
                return 0 if f % 1000000 == 0 else (1 if f % 500000 == 0 else 2)
            ordered = [f for rank in range(3) for group in groups for f in group
                       if priority(f) == rank]
        quick_ppm = min(c.quick_scan_ppm, c.max_error_ppm)
        scan_ppm = quick_ppm
        pending = iter(ordered)
        hinted = set()
        survey_candidates = set()
        cached = {f:e for f,e in self.storage.acquisition_hints(serial,c.hint_max_age_seconds).items()
                  if f in allowed and abs(e)<=c.max_error_ppm}
        prior_hints = list(cached) + [r['frequency_hz'] for r in (previous or {}).get('measurements', [])
                       if r.get('accepted') and r['frequency_hz'] in allowed]
        warmed = False
        stable_rounds = 0
        scan_index = 0
        last_progress = started
        survey_report = dict(status='skipped', reason='disabled, narrow ranges, or confirmed frequency hints available')

        def notify(**data):
            if self.progress is not None:
                self.progress(dict(serial=serial,elapsed_seconds=time.monotonic()-started,**data))

        def capture(f, correction=0, phase='measurement', warmup=0, search_ppm=None):
            self.heartbeat()
            stage='verification' if phase.startswith('verify_') else ('warmup' if phase=='warmup' else ('measuring' if f in known else 'acquisition'))
            notify(stage=stage,frequency_hz=f,applied_ppm=correction,search_ppm=search_ppm)
            remaining = deadline-time.monotonic()
            if remaining <= 0 or self.stop.is_set():
                return []
            samples = self.backend.scan(serial,f,correction,warmup,
                         timeout=min(remaining,c.scan_timeout_seconds+warmup), search_ppm=search_ppm)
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

        def remember(samples):
            for r in samples:
                if r['accepted']:
                    f = r['frequency_hz']
                    if f not in known:
                        log.info('%s: confirmed LTE carrier %.4f MHz PCI=%d margin=%.1f dB error=%+.4f ppm',
                                 serial, f/1e6, r['pci'], r['detection_margin_db'], r['ppm'])
                    known[f] = r['ppm']
                    misses[f] = 0
                    hinted.add(f)
                    cells.add((f, r['pci']))
                    if self.hints is not None:
                        self.hints.add(f)

        def hint_frequencies():
            shared = self.hints.get() if self.hints is not None else []
            return list(dict.fromkeys(f for f in prior_hints + shared
                                      if f in allowed and f not in hinted and f not in known))

        try:
            log.info('Warming %s for %.0fs with active USB sampling',serial,c.warmup_seconds)
            if cached:
                log.info('%s: resuming %d recent same-receiver acquisition hints; fresh RF verification required',serial,len(cached))
            initial_hints = hint_frequencies()
            first_frequency = initial_hints[0] if initial_hints else ordered[0]
            first = capture(first_frequency, correction=round_ppm(cached.get(first_frequency,0)),
                            phase='warmup', warmup=c.warmup_seconds,
                            search_ppm=quick_ppm)
            warmed = True
            deadline = time.monotonic() + c.timeout_seconds
            scan_index = 1
            remember(first)
            # Do not repeat an unsuccessful first probe immediately after warmup.
            pending = iter(f for f in ordered if f != first_frequency)
            if initial_hints:
                hinted.add(first_frequency)
                if not known and quick_ppm < c.max_error_ppm:
                    remember(capture(first_frequency, search_ppm=c.max_error_ppm))
            # Power only orders hypotheses. Every accepted RF measurement still
            # goes through the LTE decoder, and all remaining raster points stay.
            wide_ranges = any(high-low>=1000000 for low,high in contiguous_ranges(frequencies))
            if c.survey_enabled and wide_ranges and not initial_hints and not self.stop.is_set():
                survey_started=time.monotonic()
                log.info('%s: surveying spectrum before LTE acquisition',serial)
                notify(stage='spectrum_survey')
                try:
                    budget=min(c.survey_timeout_seconds, max(0,deadline-time.monotonic()))
                    if budget<=0:
                        raise RadioError('No time budget remains for spectrum survey')
                    bins=self.backend.survey(serial,frequencies,timeout=budget)
                    candidates,regions=rank_candidates(bins,frequencies,c.survey_margin_db,c.survey_max_candidates)
                    survey_candidates = set(candidates)
                    ordered=list(dict.fromkeys(candidates+ordered))
                    pending=iter(f for f in ordered if f!=first_frequency)
                    survey_report=dict(status='completed', duration_seconds=time.monotonic()-survey_started,
                                       bins=bins, regions=regions, candidates_hz=candidates,
                                       method='rtl_power relative broadband occupancy; acquisition hints only')
                    log.info('%s: spectrum survey ranked %d candidate centers in %d occupied regions; '
                             'LTE synchronization confirmation follows',serial,len(candidates),len(regions))
                except RadioError as e:
                    survey_report=dict(status='failed', reason=str(e), duration_seconds=time.monotonic()-survey_started)
                    log.warning('%s: %s; continuing LTE raster search',serial,e)
            while time.monotonic()<deadline and not self.stop.is_set():
                enough = (len(known)>=c.min_carriers and len(cells)>=c.min_cells
                          and (result is None or (result['cells']>=c.min_cells
                                                  and result['carriers']>=c.min_carriers
                                                  and 2*result['between_cell_spread_ppm']<=c.target_ppm)))
                todo = list(known)
                hints = hint_frequencies()
                if not enough:
                    if hints:
                        discovery = hints[0]
                        hinted.add(discovery)
                    else:
                        discovery = next(pending, None)
                        if discovery is None:
                            scan_ppm = c.max_error_ppm if scan_ppm < c.max_error_ppm else quick_ppm
                            pending = iter(ordered)
                            scan_index = 0
                            log.info('%s: starting discovery pass with +/-%.1f ppm acquisition range',
                                     serial,scan_ppm)
                            discovery = next(pending)
                        scan_index += 1
                    if discovery not in todo:
                        todo.append(discovery)
                for f in todo:
                    if f in known:
                        # Use only this receiver's own correction to reduce the
                        # number of residual-frequency hypotheses on revisits.
                        batch = capture(f, correction=round_ppm(known[f]), search_ppm=quick_ppm)
                        if not any(r['accepted'] for r in batch):
                            batch += capture(f, search_ppm=c.max_error_ppm)
                    else:
                        guess=round_ppm(cached.get(f,0))
                        batch = capture(f, correction=guess, search_ppm=quick_ppm if guess else scan_ppm)
                        if (guess or f in hints or f in survey_candidates) and not any(r['accepted'] for r in batch) and (guess or scan_ppm < c.max_error_ppm):
                            batch += capture(f, search_ppm=c.max_error_ppm)
                    rows.extend(batch)
                    if f in known and not any(r['accepted'] for r in batch):
                        misses[f]=misses.get(f,0)+1
                        if misses[f]>=c.max_reference_misses:
                            log.warning('%s: lost carrier %.4f MHz; resuming discovery',serial,f/1e6)
                            known.pop(f,None)
                            cells={key for key in cells if key[0]!=f}
                            stable_rounds=0
                    remember(batch)
                result = estimate(rows,c,now=time.monotonic()-started)
                notify(stage='measuring' if enough else 'discovery',candidate=result,
                       waiting_for=result['blocked_by'] if result else ['CRC-valid LTE references'],
                       known_carriers=len(known),raster_points=scan_index,raster_total=len(frequencies))
                if time.monotonic()-last_progress >= 30:
                    elapsed = time.monotonic()-started
                    log.info('%s: acquisition +/-%.1f ppm; searched %d/%d raster points this pass; '
                             '%d known carriers, %d observations, %.0fs elapsed; waiting=%s; candidate_ppm=%s',
                             serial,scan_ppm,scan_index,len(frequencies),len(known),len(rows),elapsed,
                             ', '.join(result['blocked_by']) if result else 'CRC-valid LTE references',
                             result['ppm'] if result else None)
                    last_progress=time.monotonic()
                stable_rounds = stable_rounds+1 if result and result['stable'] else 0
                if stable_rounds >= 3:
                    # Pair raw and corrected observations of the SAME cells. The
                    # integer API is exercised, not CellSearch's separate -c factor.
                    keys = {tuple(k) for k in result['inlier_keys']}
                    before, after = {}, {}
                    # Interleave before/after reads to reduce thermal/time bias.
                    for _ in range(3):
                        for f in dict.fromkeys(k[0] for k in keys):
                            for phase,p,output in [('verify_before',0,before),
                                                   ('verify_after',result['integer_ppm'],after)]:
                                for r in capture(f,p,phase,search_ppm=(quick_ppm if p else
                                    min(c.max_error_ppm,abs(result['ppm'])+quick_ppm))):
                                    if r['accepted'] and (f,r['pci']) in keys:
                                        output.setdefault((f,r['pci']),[]).append(r['offset_hz']/f*1e6)
                    for key in keys & before.keys() & after.keys():
                        b, a = before[key], after[key]
                        if len(b)<3 or len(a)<3:
                            continue
                        raw, corrected = st.median(b), st.median(a)
                        # Near-zero integer correction cannot demonstrate reduction;
                        # report equivalence explicitly instead of claiming a sign test.
                        after_error=result['integer_ppm']-(1+result['integer_ppm']*1e-6)*corrected
                        consistent=max(abs(-raw-result['ppm']),abs(after_error-result['ppm'])) <= max(c.target_ppm,result['uncertainty_ppm'])
                        passed = (abs(raw)-abs(corrected)>c.reference_floor_ppm
                                  and abs(corrected)<=0.5+c.target_ppm and consistent)
                        equivalent = (result['integer_ppm']==0 and abs(raw)<=c.target_ppm
                                      and abs(corrected)<=c.target_ppm and consistent)
                        verification.append(dict(frequency_hz=key[0],pci=key[1],
                            before_residual_ppm=raw,after_residual_ppm=corrected,
                            passed=passed,equivalent=equivalent,consistent_with_estimate=consistent))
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
        if status=='timeout':
            reason='Waiting for '+(', '.join(result['blocked_by']) if result else 'CRC-valid LTE references')
        notify(stage='complete',status=status,reason=reason,candidate=result)
        # Mark final statistical outliers in the report (raw observations remain immutable).
        if result:
            limits={(b['frequency_hz'],b['pci']):b for b in result['inlier_limits']}
            latest_seen={}
            for row in rows:
                if row['accepted']:
                    key=(row['frequency_hz'],row['pci'])
                    latest_seen[key]=max(latest_seen.get(key,0),row['elapsed_s'])
            for r in rows:
                within_window=r['elapsed_s']>=result['evaluated_at_elapsed_seconds']-c.stability_window_seconds
                bound=limits.get((r['frequency_hz'],r['pci']))
                r['used_in_final_estimate']=(r['accepted'] and within_window and bound is not None
                    and bound['lower_ppm']<=r['ppm']<=bound['upper_ppm'])
                if not within_window:
                    r['analysis_exclusion']='outside_stability_window'
                elif r['accepted'] and not r['used_in_final_estimate']:
                    if result['evaluated_at_elapsed_seconds']-latest_seen[(r['frequency_hz'],r['pci'])]>c.reference_max_age_seconds:
                        r['analysis_exclusion']='stale_reference'
                    else:
                        r['accepted'],r['rejection_reason'] = False,'statistical_outlier'
        now = time.time()
        report = dict(schema_version=1,id=run_id,device=device,timestamp=now,
            timestamp_utc=datetime.fromtimestamp(now,timezone.utc).isoformat(),
            duration_seconds=time.monotonic()-started,warmup_completed=warmed,
            status=status,reason=reason,method='LTE PSS/SSS + CRC-valid PBCH/MIB',
            estimate=result,verification=verification,measurements=rows,spectrum_survey=survey_report,
            recommended_ppm=result['ppm'] if result and status=='verified' else None,
            integer_ppm=result['integer_ppm'] if result and status=='verified' else None,
            confidence='conditional RF agreement' if status=='verified' else 'insufficient',
            uncertainty_description='Conservative repeatability envelope, not a certified 95% interval; common transmitter/tuner bias may exceed it',
            independence='Carrier + PCI distinguish cells, not physical sites or independent clocks',
            historical_change_ppm=(result['ppm']-previous['estimate']['ppm']) if result and previous else None,
            config=asdict(c),build_revision=os.getenv('APP_REVISION','source'))
        return self.storage.save(report)
