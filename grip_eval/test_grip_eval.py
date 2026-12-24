"""Unit and regression tests for core grip_eval parsing, config, and metrics modules."""

from __future__ import annotations

import unittest
from decimal import Decimal

from grip_eval.config import MODELS, PRICE_TABLE_USD_PER_MILLION, fallback_cost_usd, validate_model_config
from grip_eval.parsing import (
    ParsedAnswer,
    compare_answer,
    normalize_approved_equivalent,
    normalize_text,
    parse_answer,
    parse_jsonish,
)

try:
    import pandas as pd

    from grip_eval.metrics import above_baseline_score, bootstrap_metric, metric_dict

    HAS_PANDAS = True
except ImportError:
    HAS_PANDAS = False


class ParsingTests(unittest.TestCase):
    def test_parse_jsonish_decodes_json_and_python_literals(self) -> None:
        self.assertEqual(parse_jsonish('{"a": 1, "b": [2, 3]}'), {"a": 1, "b": [2, 3]})
        self.assertEqual(parse_jsonish("['red', 'blue']"), ["red", "blue"])
        self.assertEqual(parse_jsonish("plain text"), "plain text")

    def test_normalize_text_and_approved_equivalents(self) -> None:
        self.assertEqual(normalize_text("  **Hello,   World!** "), "hello, world")
        self.assertEqual(normalize_approved_equivalent("Smaller Than"), "smaller")
        self.assertEqual(normalize_approved_equivalent("None."), "neither")

    def test_numeric_parsing_with_units_and_code_fences(self) -> None:
        parsed = parse_answer("```\nANSWER: 45.0°\n```", '{"type": "degree"}', "45")
        self.assertTrue(parsed.parse_ok)
        self.assertEqual(parsed.value, Decimal("45.0"))
        self.assertTrue(compare_answer(parsed, "45", '{"type": "degree"}'))

    def test_numeric_parsing_rejects_ambiguous_multiple_numbers(self) -> None:
        parsed = parse_answer("Between 10 and 20 degrees", '{"type": "degree"}', "15")
        self.assertFalse(parsed.parse_ok)
        self.assertFalse(compare_answer(parsed, "15", '{"type": "degree"}'))

    def test_numeric_parsing_rejects_non_finite_values(self) -> None:
        parsed = parse_answer("NaN", '{"type": "numeric"}', "10")
        self.assertFalse(parsed.parse_ok)
        parsed_inf = parse_answer("Infinity", '{"type": "numeric"}', "10")
        self.assertFalse(parsed_inf.parse_ok)

    def test_tolerance_is_deliberately_ignored(self) -> None:
        parsed = parse_answer("45.1", '{"type": "numeric"}', "45", tolerance="0.5")
        self.assertTrue(parsed.parse_ok)
        self.assertFalse(compare_answer(parsed, "45", '{"type": "numeric"}', tolerance="0.5"))

    def test_structured_list_and_dict_exact_comparison(self) -> None:
        parsed_list = parse_answer('ANSWER: [1, 2.0, "smaller than"]', "exact", '[1.0, 2, "smaller"]')
        self.assertTrue(parsed_list.parse_ok)
        self.assertTrue(compare_answer(parsed_list, '[1.0, 2, "smaller"]', "exact"))

        parsed_dict = parse_answer('{"x": 3, "y": "none"}', "exact", '{"x": 3.0, "y": "neither"}')
        self.assertTrue(parsed_dict.parse_ok)
        self.assertTrue(compare_answer(parsed_dict, '{"x": 3.0, "y": "neither"}', "exact"))

        wrong_bool = parse_answer('{"x": true}', "exact", '{"x": 1}')
        self.assertTrue(wrong_bool.parse_ok)
        self.assertFalse(compare_answer(wrong_bool, '{"x": 1}', "exact"))

    def test_acceptance_set_categorical_matching(self) -> None:
        fmt = '{"type": "categorical", "acceptance_set": ["smaller", "equal"]}'
        parsed = parse_answer("ANSWER: smaller than", fmt, "smaller")
        self.assertTrue(parsed.parse_ok)
        self.assertTrue(compare_answer(parsed, "smaller", fmt))

    def test_empty_response_fails_cleanly(self) -> None:
        parsed = parse_answer("   ", "exact", "A")
        self.assertEqual(parsed, ParsedAnswer(False, error="empty response"))
        self.assertFalse(compare_answer(parsed, "A", "exact"))


class ConfigTests(unittest.TestCase):
    def test_all_models_validate_and_have_price_entries(self) -> None:
        for key in MODELS:
            cfg = validate_model_config(key)
            self.assertIn("slug", cfg)
            self.assertIn(key, PRICE_TABLE_USD_PER_MILLION)

    def test_unknown_model_key_raises_key_error(self) -> None:
        with self.assertRaises(KeyError):
            validate_model_config("nonexistent_model_key")

    def test_fallback_cost_usd_computation(self) -> None:
        cost = fallback_cost_usd("deepseek_v4_1_flash", 1_000_000, 500_000, 500_000)
        self.assertAlmostEqual(cost, 0.15 + 0.30 + 0.30, places=6)

        cost_with_req = fallback_cost_usd("perplexity_sonar_pro", 0, 0, 0)
        self.assertAlmostEqual(cost_with_req, 0.005, places=6)


@unittest.skipUnless(HAS_PANDAS, "pandas is required for grip_eval.metrics tests")
class MetricsTests(unittest.TestCase):
    def test_above_baseline_score_edge_cases(self) -> None:
        self.assertAlmostEqual(above_baseline_score(0.75, 0.5), 0.5)
        self.assertIsNone(above_baseline_score(1.0, 1.0))

    def test_bootstrap_metric_is_deterministic_and_grouped_by_item(self) -> None:
        frame = pd.DataFrame(
            {
                "domain": ["plane", "plane", "solid", "solid", "physical", "physical"],
                "stem": ["s1", "s1", "s2", "s2", "s3", "s3"],
                "ground_truth": ["A", "B", "A", "B", "A", "B"],
                "correct": [True, True, True, False, False, False],
            }
        )
        m1 = bootstrap_metric(frame, "correct", resamples=500, seed=123)
        m2 = bootstrap_metric(frame, "correct", resamples=500, seed=123)
        self.assertEqual(m1, m2)
        self.assertEqual(m1.rows, 6)
        self.assertEqual(m1.items, 3)
        self.assertAlmostEqual(m1.accuracy, 0.5)
        self.assertFalse(m1.no_signal)
        flat = metric_dict("test", m1)
        self.assertEqual(flat["test_items"], 3)

    def test_bootstrap_metric_validation_errors(self) -> None:
        empty = pd.DataFrame(columns=["domain", "stem", "ground_truth", "correct"])
        with self.assertRaises(ValueError):
            bootstrap_metric(empty, "correct")

        single = pd.DataFrame(
            {"domain": ["plane"], "stem": ["s1"], "ground_truth": ["A"], "correct": [True]}
        )
        with self.assertRaises(ValueError):
            bootstrap_metric(single, "correct", resamples=0)
        summary = bootstrap_metric(single, "correct", resamples=50, seed=7)
        self.assertTrue(summary.no_signal)
        self.assertIsNone(summary.above_baseline)


if __name__ == "__main__":
    unittest.main()
