from __future__ import annotations

import math
import unittest

from tests.support import ROOT  # noqa: F401

from beamplanner_status import KNOWN, UNKNOWN
from beamplanner.gain import REFERENCE_PRIOR, compute_gain, covariance_from_prior
from beamplanner.utility import compute_utility, prepare_policy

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
    def test_reference_prior_is_in_range_and_range_rate_units(self):
        prior = covariance_from_prior(REFERENCE_PRIOR)
        self.assertEqual(prior, [[100_000_000.0, 0.0], [0.0, 1.0]])
        noise = [[100.0, 0.0], [0.0, 0.01]]
        self.assertAlmostEqual(compute_gain(prior, noise).g_nats,
                               0.5 * math.log((1 + 100_000_000 / 100) * (1 + 1 / 0.01)))

    def test_analytic_gain_is_ln_101(self) -> None:
        result = compute_gain([[10000.0, 0.0], [0.0, 1.0]], [[100.0, 0.0], [0.0, 0.01]])
        self.assertEqual(result.status, KNOWN)
        self.assertAlmostEqual(result.g_nats, math.log(101), places=10)
        self.assertAlmostEqual(result.area_ratio, 1 / 101, places=10)

    def test_non_positive_definite_prior_is_unknown(self) -> None:
        result = compute_gain([[1.0, 2.0], [2.0, 1.0]], [[1.0, 0.0], [0.0, 1.0]])
        self.assertEqual(result.status, UNKNOWN)
        self.assertIsNone(result.g_nats)

    def test_measurement_uncertainty_increases_gain(self) -> None:
        low_noise = compute_gain([[10000.0, 0.0], [0.0, 1.0]], [[10.0, 0.0], [0.0, 0.001]])
        high_noise = compute_gain([[10000.0, 0.0], [0.0, 1.0]], [[1000.0, 0.0], [0.0, 0.1]])
        self.assertGreater(low_noise.g_nats, high_noise.g_nats)

    def test_utility_is_bounded_and_decreases_with_duration(self) -> None:
        short = compute_utility(
            g_nats=math.log(101),
            g_status=KNOWN,
            remaining_seconds=86400,
            duration_s=300,
            setup_s=480,
            policy=prepare_policy(POLICY),
        )
        long = compute_utility(
            g_nats=math.log(101),
            g_status=KNOWN,
            remaining_seconds=86400,
            duration_s=1800,
            setup_s=480,
            policy=prepare_policy(POLICY),
        )
        self.assertEqual(short.status, KNOWN)
        self.assertGreater(short.value, long.value)
        self.assertLess(short.value, 1.0)

    def test_unknown_gain_does_not_become_zero(self) -> None:
        result = compute_utility(
            g_nats=None,
            g_status=UNKNOWN,
            remaining_seconds=86400,
            duration_s=900,
            setup_s=480,
            policy=prepare_policy(POLICY),
        )
        self.assertEqual(result.status, UNKNOWN)
        self.assertIsNone(result.value)
        self.assertTrue(result.unknown)

    def test_policy_names_each_missing_weight_and_reference_even_when_zero(self):
        for section in ("weights", "refs"):
            for key in POLICY[section]:
                with self.subTest(key=key), self.assertRaisesRegex(ValueError, f"缺少.*{key}"):
                    prepare_policy({**POLICY, section: {k: v for k, v in POLICY[section].items() if k != key}})
        self.assertEqual(prepare_policy(POLICY).weights["w_e"], 0)

    def test_prior_distinguishes_explicit_zero_correlation_from_missing(self):
        prior = {"sigma_range_m": 10, "sigma_range_rate_mps": 2}
        self.assertIsNone(covariance_from_prior(prior))
        self.assertIsNone(covariance_from_prior({**prior, "correlation": "unknown"}))
        self.assertIsNone(covariance_from_prior({**prior, "correlation": False}))
        self.assertEqual(covariance_from_prior({**prior, "correlation": 0}), [[100, 0], [0, 4]])

    def test_policy_rejects_bad_weights(self) -> None:
        with self.assertRaises(ValueError):
            prepare_policy({**POLICY, "weights": {"w_g": 0.0, "w_u": 0.2, "w_t": 0.8, "w_e": 0, "w_c": 0}})


if __name__ == "__main__":
    unittest.main()
