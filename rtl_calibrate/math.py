"""Frequency model and conservative, cell-balanced robust statistics."""
import math
import statistics as st
from collections import defaultdict


def oscillator_ppm(frequency_hz, offset_hz, applied_ppm=0):
    """librtlsdr convention: positive correction describes a fast crystal.

    CellSearch rescales sample time using its estimated common tuner/ADC
    clock ratio k=(f-d)/f. Thus e=(1+p*1e-6)*(1-d/f)-1. This is
    equivalent to converting its crystal factor c=f/(f-d) via e=1/c-1
    when p=0. d is CellSearch physical-Hz FOE, not raw FFT-bin Hz.
    """
    if frequency_hz <= 0 or frequency_hz - offset_hz <= 0:
        raise ValueError('Invalid frequency')
    return applied_ppm - (1 + applied_ppm * 1e-6) * offset_hz / frequency_hz * 1e6


def predicted_offset(frequency_hz, error_ppm, applied_ppm=0):
    return frequency_hz * (applied_ppm-error_ppm)*1e-6/(1+applied_ppm*1e-6)


def round_ppm(value):
    return int(math.copysign(math.floor(abs(value) + 0.5), value))


def estimate(rows, config, now=None):
    latest=max((r['elapsed_s'] for r in rows),default=0) if now is None else now
    window=getattr(config,'stability_window_seconds',180)
    age=getattr(config,'reference_max_age_seconds',45)
    recent=[r for r in rows if r.get('accepted') and r['elapsed_s']>=latest-window]
    last_seen={}
    for r in recent:
        key=(r['frequency_hz'],r['pci'])
        last_seen[key]=max(last_seen.get(key,0),r['elapsed_s'])
    good=[r for r in recent if latest-last_seen[(r['frequency_hz'],r['pci'])]<=age]
    if not good:
        return None
    # Filter bursts within each cell first, then compare cell centers with equal
    # weight. A frequently observed strong cell cannot outvote two references.
    raw_groups=defaultdict(list)
    for r in good:
        raw_groups[(r['frequency_hz'],r['pci'])].append(r)
    local={}
    filtered={}
    for key,rs in raw_groups.items():
        med=st.median(r['ppm'] for r in rs)
        mad=st.median(abs(r['ppm']-med) for r in rs)
        limit=max(config.outlier_floor_ppm,4.5*1.4826*mad)
        local[key]=(med,limit)
        filtered[key]=[r for r in rs if abs(r['ppm']-med)<=limit]
    centers=[st.median(r['ppm'] for r in rs) for rs in filtered.values()]
    center=st.median(centers)
    mad=st.median(abs(value-center) for value in centers)
    cutoff=max(config.outlier_floor_ppm,4.5*1.4826*mad)
    groups={key:rs for key,rs in filtered.items()
            if abs(st.median(r['ppm'] for r in rs)-center)<=cutoff}
    # Each cell has equal weight: repeated measurements of one strong cell cannot
    # swamp another transmitter. PCI+carrier is a proxy, not a site identity.
    means = [st.mean(r['ppm'] for r in rs) for rs in groups.values()]
    if not means:
        return None
    value = st.mean(means)
    within = max((st.stdev(r['ppm'] for r in rs) if len(rs)>1 else math.inf)
                 for rs in groups.values())
    between = st.stdev(means) if len(means)>1 else 0.0
    # Do not reduce the uncertainty through pseudo-independent samples or cells.
    uncertainty = max(config.reference_floor_ppm, 2 * within, 2 * between)
    slopes = []
    spans = []
    for rs in groups.values():
        t0 = min(r['elapsed_s'] for r in rs)
        xs = [r['elapsed_s']-t0 for r in rs]
        ys = [r['ppm'] for r in rs]
        xm, ym = st.mean(xs), st.mean(ys)
        denom = sum((x-xm)**2 for x in xs)
        slopes.append(sum((x-xm)*(y-ym) for x,y in zip(xs,ys))/denom*60 if denom else math.inf)
        spans.append(max(xs))
    drift = max(slopes, key=abs)
    carriers = len({k[0] for k in groups})
    stable = (len(groups)>=config.min_cells and carriers>=config.min_carriers
              and min(map(len, groups.values()))>=config.min_samples
              and min(spans)>=config.measurement_seconds
              and uncertainty<=config.target_ppm and abs(drift)<=config.max_drift_ppm_min)
    blocked=[]
    if len(groups)<config.min_cells:
        blocked.append(f'cells {len(groups)}/{config.min_cells}')
    if carriers<config.min_carriers:
        blocked.append(f'carriers {carriers}/{config.min_carriers}')
    if min(map(len,groups.values()))<config.min_samples:
        blocked.append(f'samples {min(map(len,groups.values()))}/{config.min_samples} per cell')
    if min(spans)<config.measurement_seconds:
        blocked.append(f'observation span {min(spans):.1f}/{config.measurement_seconds:g}s')
    if uncertainty>config.target_ppm:
        blocked.append(f'uncertainty {uncertainty:.4g}>{config.target_ppm:g} ppm')
    if abs(drift)>config.max_drift_ppm_min:
        blocked.append(f'drift {abs(drift):.4g}>{config.max_drift_ppm_min:g} ppm/min')
    return dict(ppm=value, integer_ppm=round_ppm(value), uncertainty_ppm=uncertainty,
                drift_ppm_min=drift, cells=len(groups), carriers=carriers,
                samples=sum(map(len, groups.values())), stable=stable,
                inlier_keys=[list(k) for k in groups], outlier_cutoff_ppm=cutoff,
                blocked_by=blocked, observation_span_seconds=min(spans), window_seconds=window,
                within_cell_spread_ppm=within, between_cell_spread_ppm=between,
                evaluated_at_elapsed_seconds=latest,
                inlier_limits=[dict(frequency_hz=k[0],pci=k[1],lower_ppm=local[k][0]-local[k][1],
                                    upper_ppm=local[k][0]+local[k][1]) for k in groups])
