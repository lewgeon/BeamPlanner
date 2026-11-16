from __future__ import annotations

import math
import unittest

from tests.support import ROOT  # noqa: F401

from beamplanner.gain import analytic_case, compute_gain
from beamplanner.utility import compute_utility, validate_policy

POLICY = {
    "version": "test",
    "weights": {"w_g": 0.5, "w_u": 0.2, "w_t": 0.3, "w_e": 0.0, "w_c": 0.0},
    "refs": {
        "g_ref_nats": 1.0,
        "t_ref_seconds": 3600.0,
        "e_ref_kwh": 1000.0,
        "c_ref_money": 1000.0,
    },
}


class GainUtilityTests(unittest.TestCase):
    def test_analytic_gain_is_ln_101(self) -> None:
        result = analytic_case()
        self.assertEqual(result.status, "known")
        self.assertAlmostEqual(result.g_nats, math.log(101), places=10)
        self.assertAlmostEqual(result.area_ratio, 1 / 101, places=10)

    def test_non_positive_definite_prior_is_unknown(self) -> None:
        result = compute_gain([[1.0, 2.0], [2.0, 1.0]], [[1.0, 0.0], [0.0, 1.0]])
        self.assertEqual(result.status, "unknown")
        self.assertIsNone(result.g_nats)

    def test_measurement_uncertainty_increases_gain(self) -> None:
        low_noise = compute_gain([[10000.0, 0.0], [0.0, 1.0]], [[10.0, 0.0], [0.0, 0.001]])
        high_noise = compute_gain([[10000.0, 0.0], [0.0, 1.0]], [[1000.0, 0.0], [0.0, 0.1]])
        self.assertGreater(low_noise.g_nats, high_noise.g_nats)

    def test_utility_is_bounded_and_decreases_with_duration(self) -> None:
        short = compute_utility(
            g_nats=math.log(101),
            g_status="known",
            remaining_seconds=86400,
            duration_s=300,
            setup_s=480,
            policy=POLICY,
        )
        long = compute_utility(
            g_nats=math.log(101),
            g_status="known",
            remaining_seconds=86400,
            duration_s=1800,
            setup_s=480,
            policy=POLICY,
        )
        self.assertEqual(short.status, "known")
        self.assertGreater(short.value, long.value)
        self.assertLess(short.value, 1.0)

    def test_unknown_gain_does_not_become_zero(self) -> None:
        result = compute_utility(
            g_nats=None,
            g_status="unknown",
            remaining_seconds=86400,
            duration_s=900,
            setup_s=480,
            policy=POLICY,
        )
        self.assertEqual(result.status, "unknown")
        self.assertIsNone(result.value)
        self.assertTrue(result.unknown)

    def test_policy_rejects_bad_weights(self) -> None:
        with self.assertRaises(ValueError):
            validate_policy({**POLICY, "weights": {"w_g": 0.0, "w_u": 0.2, "w_t": 0.8, "w_e": 0, "w_c": 0}})


if __name__ == "__main__":
    unittest.main()