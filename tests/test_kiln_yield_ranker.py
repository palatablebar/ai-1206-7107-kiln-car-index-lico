from decimal import Decimal
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kiln_car_index.car_slot_retriever import RetrievedCarCandidate
from kiln_car_index.kiln_yield_ranker import (
    CarYieldInput,
    KilnYieldError,
    KilnYieldRanker,
    pad_temperature_batch,
    stable_logsumexp,
    stable_softmax,
)


class TestKilnYieldRanker(unittest.TestCase):
    def test_extreme_logits_stability_against_decimal_oracle(self):
        logits = [500.0, -500.0, 499.25]
        lse = stable_logsumexp(logits)
        probs = stable_softmax(logits)

        dec_exps = [Decimal(str(x)).exp() for x in logits]
        dec_sum = sum(dec_exps)
        dec_lse = float(dec_sum.ln())
        dec_probs = [float(d / dec_sum) for d in dec_exps]

        self.assertLess(abs(lse - dec_lse), 1e-6)
        for p, dp in zip(probs, dec_probs):
            self.assertLess(abs(p - dp), 1e-6)

        neg_logits = [-500.0, -501.0, -502.0]
        neg_probs = stable_softmax(neg_logits)
        self.assertAlmostEqual(sum(neg_probs), 1.0, places=9)

    def test_batch_invariance_with_variable_length_padding(self):
        ranker = KilnYieldRanker()
        short_car = CarYieldInput("KC-001", 0.032, (648.0, 1280.0, 420.0), 2.42, 1350.0)
        long_car = CarYieldInput(
            "KC-002", 0.031, (650.0, 1050.0, 1280.0, 1310.0, 1308.0, 418.0), 2.46, 1480.0
        )
        single_a = ranker.score_single(short_car)
        single_b = ranker.score_single(long_car)

        padded = pad_temperature_batch([short_car, long_car], pad_value=-9999.0)
        batch_out = ranker.score_batch(padded)

        self.assertLess(abs(single_a.yield_probability - batch_out[0].yield_probability), 1e-6)
        self.assertLess(abs(single_a.expected_yield_score - batch_out[0].expected_yield_score), 1e-6)
        self.assertLess(abs(single_b.yield_probability - batch_out[1].yield_probability), 1e-6)
        self.assertEqual(batch_out[0].valid_steps, 3)
        self.assertEqual(batch_out[1].valid_steps, 6)

    def test_softmax_probabilities_sum_to_one(self):
        probs = stable_softmax([-12.5, 0.0, 4.2, 8.8])
        self.assertAlmostEqual(sum(probs), 1.0, places=9)
        self.assertGreater(probs[3], probs[2])

    def test_rank_candidates_deterministic_ordering(self):
        ranker = KilnYieldRanker()
        cands = [
            RetrievedCarCandidate(
                car_id="KC-002",
                rrf_score=0.025,
                zone_bm25_score=1.1,
                density_compat_score=0.7,
                zone_rank=2,
                density_rank=2,
                config_hash="h1",
                firing_zone="soak_1310",
                atmosphere="reduction",
                batts_spec="SiC",
                load_weight_kg=1600.0,
                ware_density_g_cm3=2.1,
                zone_temps_c=(650.0, 1100.0),
            ),
            RetrievedCarCandidate(
                car_id="KC-001",
                rrf_score=0.033,
                zone_bm25_score=1.5,
                density_compat_score=0.95,
                zone_rank=1,
                density_rank=1,
                config_hash="h1",
                firing_zone="firing_1280",
                atmosphere="reduction",
                batts_spec="SiC",
                load_weight_kg=1380.0,
                ware_density_g_cm3=2.42,
                zone_temps_c=(648.0, 1048.0, 1280.0, 420.0),
            ),
        ]
        ranked = ranker.rank_candidates(cands)
        self.assertEqual([r.car_id for r in ranked], ["KC-001", "KC-002"])

    def test_invalid_mask_or_non_finite_rejected(self):
        with self.assertRaises(KilnYieldError):
            stable_logsumexp([])
        with self.assertRaises(KilnYieldError):
            stable_softmax([1.0, float("nan")])
        with self.assertRaises(KilnYieldError):
            CarYieldInput(
                "KC-001",
                0.02,
                (1280.0, 420.0),
                2.4,
                1300.0,
                valid_mask=(False, False),
            )

    def test_temperature_scaling_monotone_behavior(self):
        hot = KilnYieldRanker(temperature_scale=2.0)
        sharp = KilnYieldRanker(temperature_scale=0.5)
        item = CarYieldInput("KC-001", 0.032, (650.0, 1280.0, 420.0), 2.42, 1380.0)
        self.assertGreater(sharp.score_single(item).yield_probability, hot.score_single(item).yield_probability)


if __name__ == "__main__":
    unittest.main()
