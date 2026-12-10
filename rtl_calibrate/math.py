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


def estimate(rows, config):
    good = [r for r in rows if r.get('accepted')]
    if not good:
        return None
    center = st.median(r['ppm'] for r in good)
    mad = st.median(abs(r['ppm'] - center) for r in good)
    cutoff = max(config.outlier_floor_ppm, 4.5 * 1.4826 * mad)
    groups = defaultdict(list)
    for r in good:
        if abs(r['ppm'] - center) <= cutoff:
            groups[(r['frequency_hz'], r['pci'])].append(r)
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
    return dict(ppm=value, integer_ppm=round_ppm(value), uncertainty_ppm=uncertainty,
                drift_ppm_min=drift, cells=len(groups), carriers=carriers,
                samples=sum(map(len, groups.values())), stable=stable,
                inlier_keys=[list(k) for k in groups], outlier_cutoff_ppm=cutoff)
