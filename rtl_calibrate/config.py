from dataclasses import dataclass
import math
import os

# 3GPP TS 36.101 DL raster endpoints; no operator allocations or tower list.
BANDS = {28: (758000000, 802900000), 8: (925000000, 959900000),
         3: (1805000000, 1879900000), 1: (2110000000, 2169900000),
         5: (869000000, 893900000), 20: (791000000, 820900000),
         7: (2620000000, 2689900000)}

@dataclass
class Config:
    data_dir: str = '/data'
    bands: str = '28,8,3,1'
    scan_ranges: str = ''
    serials: str = ''
    warmup_seconds: float = 300
    measurement_seconds: float = 60
    timeout_seconds: float = 3600
    scan_timeout_seconds: float = 30
    interval_seconds: float = 86400
    poll_seconds: float = 10
    target_ppm: float = 0.5
    reference_floor_ppm: float = 0.1
    outlier_floor_ppm: float = 0.5
    max_drift_ppm_min: float = 0.1
    min_margin_db: float = 3
    max_error_ppm: float = 150
    quick_scan_ppm: float = 10
    survey_enabled: int = 1
    survey_seconds: int = 2
    survey_timeout_seconds: float = 30
    survey_margin_db: float = 6
    survey_max_candidates: int = 64
    survey_gain: str = '20'
    rtl_power: str = '/usr/bin/rtl_power'
    max_parallel_devices: int = 2
    persistent_backend: int = 1
    tune_settle_seconds: float = .05
    stability_window_seconds: float = 180
    reference_max_age_seconds: float = 45
    max_reference_misses: int = 3
    hint_max_age_seconds: float = 86400
    min_samples: int = 5
    min_cells: int = 2
    min_carriers: int = 2
    max_frequency_hz: int = 1766000000
    cellsearch: str = '/usr/local/bin/CellSearch'

    @classmethod
    def from_env(cls):
        values = {}
        for name in cls.__dataclass_fields__:
            raw = os.getenv(name.upper())
            if raw is not None:
                values[name] = cls.__dataclass_fields__[name].type(raw)
        result = cls(**values)
        for name in cls.__dataclass_fields__:
            value = getattr(result, name)
            if isinstance(value, (int, float)):
                if not math.isfinite(value) or value < 0:
                    raise ValueError(f'{name} must be finite and nonnegative')
        for name in ('timeout_seconds','scan_timeout_seconds','poll_seconds','min_samples','min_cells','min_carriers','max_frequency_hz','outlier_floor_ppm','quick_scan_ppm','max_parallel_devices','survey_seconds','survey_timeout_seconds','survey_max_candidates'):
            if getattr(result, name) <= 0:
                raise ValueError(f'{name} must be positive')
        if result.min_samples < 2 or result.target_ppm < result.reference_floor_ppm:
            raise ValueError('Need >=2 samples and target >= reference uncertainty floor')
        if result.max_error_ppm>1000:
            raise ValueError('max_error_ppm must be <=1000 for the native scanner')
        if result.stability_window_seconds < result.measurement_seconds:
            raise ValueError('stability_window_seconds must cover measurement_seconds')
        if result.reference_max_age_seconds <= 0 or result.max_reference_misses < 1 or result.hint_max_age_seconds <= 0:
            raise ValueError('reference age, miss limit and hint age must be positive')
        if result.persistent_backend not in (0,1):
            raise ValueError('persistent_backend must be 0 or 1')
        if result.survey_enabled not in (0,1):
            raise ValueError('survey_enabled must be 0 or 1')
        if result.survey_gain != 'auto' and not math.isfinite(float(result.survey_gain)):
            raise ValueError('survey_gain must be auto or finite dB')
        result.frequencies()
        return result

    def frequencies(self):
        ranges = []
        if self.scan_ranges:
            for part in self.scan_ranges.split(','):
                ends = part.split(':')
                ranges.append((int(ends[0]), int(ends[-1])))
        else:
            for band in self.bands.split(','):
                try:
                    ranges.append(BANDS[int(band)])
                except KeyError:
                    raise ValueError(f'Unknown band {band}; supply SCAN_RANGES in Hz') from None
        result = []
        for start, end in ranges:
            if start < 1000000 or end < start or start % 100000 or end % 100000:
                raise ValueError('Ranges must be ascending Hz on the LTE 100 kHz raster')
            result.extend(range(start, min(end,self.max_frequency_hz)+1, 100000))
        result = list(dict.fromkeys(result))
        if not result:
            raise ValueError('No frequencies within configured tuner limit')
        return result
