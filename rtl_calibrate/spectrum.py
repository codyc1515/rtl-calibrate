"""Power-survey parsing and acquisition ranking; never a frequency reference."""
import csv
import io
import math
import statistics as st


# LTE occupied subcarrier bandwidths: 6, 15, 25, 50, 75, 100 resource blocks.
OCCUPIED_BANDWIDTHS = tuple(n * 180000 for n in (6, 15, 25, 50, 75, 100))


def contiguous_ranges(frequencies):
    groups = []
    for f in sorted(set(frequencies)):
        if groups and f == groups[-1][1] + 100000:
            groups[-1] = (groups[-1][0], f)
        else:
            groups.append((f, f))
    return groups


def parse_power_csv(text):
    """Use the actual bin width; rtl_power may choose a smaller FFT-bin size."""
    bins = []
    for row in csv.reader(io.StringIO(text)):
        if not row or not any(field.strip() for field in row):
            continue
        if len(row) < 7:
            raise ValueError('Incomplete rtl_power CSV record')
        low, high, step = map(float, row[2:5])
        samples = float(row[5])
        if (not all(math.isfinite(x) for x in (low,high,step,samples))
                or low<=0 or high<=low or step<=0 or samples<=0):
            raise ValueError('Invalid rtl_power frequency/sample metadata')
        for i, raw in enumerate(row[6:]):
            value=float(raw)
            # Zero-power bins are emitted as -inf by some rtl_power versions.
            if not math.isfinite(value):
                continue
            frequency=low + (i+.5)*step
            if frequency<=high+step*.5:
                bins.append(dict(frequency_hz=frequency,power_db=value,bin_hz=step))
    return bins


def rank_candidates(bins, frequencies, margin_db=6, limit=64):
    """Find broadband occupancy and suggest LTE centers plus nearby raster points.

    Power is relative and only orders hypotheses. No candidate is accepted as LTE
    until CellSearch independently decodes synchronization and a CRC-valid MIB.
    """
    allowed=set(frequencies)
    regions=[]
    for start,end in contiguous_ranges(frequencies):
        band=sorted((b for b in bins if start-100000<=b['frequency_hz']<=end+100000),
                    key=lambda b:b['frequency_hz'])
        if len(band)<5:
            continue
        powers=sorted(b['power_db'] for b in band)
        floor=powers[int((len(powers)-1)*.2)]
        active=[b for b in band if b['power_db']>=floor+margin_db]
        groups=[]
        for b in active:
            # Bridge an occasional notch (including a DC notch) within a block.
            if groups and b['frequency_hz']-groups[-1][-1]['frequency_hz']<=3*max(b['bin_hz'],groups[-1][-1]['bin_hz']):
                groups[-1].append(b)
            else:
                groups.append([b])
        for group in groups:
            step=st.median(b['bin_hz'] for b in group)
            low=group[0]['frequency_hz']-step/2
            high=group[-1]['frequency_hz']+step/2
            width=high-low
            # Reject single-bin spikes and narrow interferers.
            if width<1000000 or len(group)*step<width*.6:
                continue
            score=st.median(b['power_db'] for b in group)-floor
            centers=[(low+high)/2]
            for bandwidth in OCCUPIED_BANDWIDTHS:
                if bandwidth<=width+2*step:
                    centers.extend((low+bandwidth/2,high-bandwidth/2))
            proposed=[]
            for center in centers:
                nearest=int(math.floor(center/100000+.5))*100000
                # Account for bin uncertainty and the uncalibrated oscillator.
                for delta in (0,-100000,100000,-200000,200000):
                    f=nearest+delta
                    if f in allowed and low-200000<=f<=high+200000 and f not in proposed:
                        proposed.append(f)
            regions.append(dict(low_hz=low,high_hz=high,margin_db=score,candidates=proposed))
    regions.sort(key=lambda r:r['margin_db'],reverse=True)
    ranked=[]
    # Interleave regions so one loud interferer cannot consume the whole budget.
    depth=0
    while regions and len(ranked)<limit:
        added=False
        for region in regions:
            if depth<len(region['candidates']):
                f=region['candidates'][depth]
                if f not in ranked:
                    ranked.append(f)
                    added=True
                    if len(ranked)>=limit:
                        break
        if not added and all(depth>=len(r['candidates'])-1 for r in regions):
            break
        depth+=1
    summary=[{k:v for k,v in r.items() if k!='candidates'} for r in regions]
    return ranked,summary
