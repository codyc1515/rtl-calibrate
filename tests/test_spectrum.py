import math
import unittest

from rtl_calibrate.spectrum import contiguous_ranges, parse_power_csv, rank_candidates


class SpectrumTests(unittest.TestCase):
    def test_csv_uses_reported_resolution_and_ignores_nonfinite_bins(self):
        rows=parse_power_csv('2026-12-10, 00:00:00, 780000000, 780500000, 125000, 100, -50, -inf, nan, -60')
        self.assertEqual(len(rows),2)
        self.assertEqual(rows[0]['frequency_hz'],780062500)
        self.assertEqual(rows[1]['frequency_hz'],780437500)
        for bad in ('garbage', 'date, time, 780000000, 781000000, 0, 1, -50',
                    'date, time, 780000000, 781000000, 100000, 0, -50'):
            with self.assertRaises(ValueError):
                parse_power_csv(bad)

    def test_broadband_center_prioritized_and_narrow_spike_ignored(self):
        frequencies=list(range(760000000,774000001,100000))
        powers=[-80]*20+[-40]*90+[-80]*30
        powers[5]=-5  # A louder narrow interferer must not be the first candidate.
        bins=[dict(frequency_hz=760050000+i*100000,power_db=p,bin_hz=100000)
              for i,p in enumerate(powers)]
        ranked,regions=rank_candidates(bins,frequencies)
        self.assertEqual(ranked[0],766500000)
        self.assertNotIn(760500000,ranked)
        self.assertEqual(len(regions),1)
        self.assertTrue(set(ranked)<=set(frequencies))

    def test_adjacent_blocks_and_multiple_regions_remain_candidates(self):
        f=list(range(760000000,800000001,100000))
        bins=[dict(frequency_hz=x+50000,power_db=(-35 if 765000000<=x<774000000 else
                  -45 if 785000000<=x<794000000 else -80),bin_hz=100000) for x in f]
        ranked,regions=rank_candidates(bins,f,limit=8)
        self.assertEqual(ranked[:2],[769500000,789500000])
        self.assertEqual(len(regions),2)
        self.assertLessEqual(len(ranked),8)

    def test_uniform_noise_has_no_candidate_and_ranges_remain_separate(self):
        f=list(range(780000000,782000001,100000))
        bins=[dict(frequency_hz=x+50000,power_db=-80,bin_hz=100000) for x in f]
        self.assertEqual(rank_candidates(bins,f),([],[]))
        self.assertEqual(contiguous_ranges([780000000,780100000,950000000]),
                         [(780000000,780100000),(950000000,950000000)])
