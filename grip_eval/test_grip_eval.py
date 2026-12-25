"""Unit and regression tests for core grip_eval parsing, config, and metrics modules."""

from __future__ import annotations

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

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

    from grip_eval.manifest import MANIFEST_COLUMNS, load_manifest, select_models
    from grip_eval.metrics import above_baseline_score, bootstrap_metric, metric_dict

    HAS_PANDAS = True
except ImportError:
    HAS_PANDAS = False

try:
    from grip_eval.openrouter import _response_text, _usage_fields

    HAS_OPENAI = True
except ImportError:
    HAS_OPENAI = False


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

    def test_markdown_bold_and_repeated_answer_prefixes(self) -> None:
        for raw in (
            "**ANSWER:** [1, 2]",
            "**ANSWER: [1, 2]**",
            "ANSWER: **[1, 2]**",
            "ANSWER: `[1, 2]`",
        ):
            parsed = parse_answer(raw, "exact", "[1, 2]")
            self.assertTrue(parsed.parse_ok, raw)
            self.assertTrue(compare_answer(parsed, "[1, 2]", "exact"), raw)

        parsed_colon_outside = parse_answer("**Answer**: yes", "exact", "yes")
        self.assertTrue(parsed_colon_outside.parse_ok)
        self.assertTrue(compare_answer(parsed_colon_outside, "yes", "exact"))

        parsed_repeated = parse_answer(
            "To find the answer: sum 20 and 22. Final ANSWER: 42",
            '{"type": "numeric"}',
            "42",
        )
        self.assertTrue(parsed_repeated.parse_ok)
        self.assertEqual(parsed_repeated.value, Decimal("42"))
        self.assertTrue(compare_answer(parsed_repeated, "42", '{"type": "numeric"}'))

    def test_structured_comparison_rejects_non_finite_floats(self) -> None:
        parsed_inf = parse_answer('{"x": Infinity}', "exact", '{"x": Infinity}')
        self.assertTrue(parsed_inf.parse_ok)
        self.assertFalse(compare_answer(parsed_inf, '{"x": Infinity}', "exact"))

        parsed_nan = parse_answer("[NaN]", "exact", "[NaN]")
        self.assertTrue(parsed_nan.parse_ok)
        self.assertFalse(compare_answer(parsed_nan, "[NaN]", "exact"))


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


@unittest.skipUnless(HAS_PANDAS, "pandas is required for grip_eval.manifest tests")
class ManifestTests(unittest.TestCase):
    def test_select_models_preserves_config_order_and_deduplicates(self) -> None:
        available = ["alpha", "beta", "gamma"]
        self.assertEqual(select_models("gamma, alpha, gamma", available), ["alpha", "gamma"])
        default_copy = select_models(None, available)
        self.assertEqual(default_copy, available)
        self.assertIsNot(default_copy, available)
        self.assertEqual(select_models(" , ", available), available)
        with self.assertRaises(ValueError):
            select_models("alpha,unknown", available)

    def test_load_manifest_rejects_non_integer_levels_and_duplicates(self) -> None:
        def _write_csv(rows: list[dict[str, str]]) -> Path:
            tmp = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False)
            pd.DataFrame(rows, columns=MANIFEST_COLUMNS).to_csv(tmp.name, index=False)
            tmp.close()
            self.addCleanup(lambda p=tmp.name: Path(p).unlink(missing_ok=True))
            return Path(tmp.name)

        base_row = {
            "row_id": "r1",
            "domain": "plane",
            "stem": "s1",
            "image_path": "img.png",
            "question_id": "q1",
            "level": "3",
            "prompt": "?",
            "ground_truth": "A",
            "answer_format": "exact",
            "tolerance": "",
            "in_core_subset": "true",
        }
        valid = load_manifest(_write_csv([base_row]))
        self.assertEqual(int(valid.loc[0, "level"]), 3)
        self.assertTrue(bool(valid.loc[0, "in_core_subset"]))

        float_level_row = dict(base_row, level="2.9")
        with self.assertRaises(ValueError):
            load_manifest(_write_csv([float_level_row]))

        with self.assertRaises(ValueError):
            load_manifest(_write_csv([base_row, base_row]))


@unittest.skipUnless(HAS_OPENAI, "openai is required for grip_eval.openrouter tests")
class OpenRouterTests(unittest.TestCase):
    def test_response_text_handles_string_and_multipart_content(self) -> None:
        self.assertEqual(
            _response_text({"choices": [{"message": {"content": "ANSWER: 5"}}]}),
            "ANSWER: 5",
        )
        self.assertEqual(
            _response_text(
                {
                    "choices": [
                        {"message": {"content": [{"type": "text", "text": "ANSWER: "}, {"type": "text", "text": "5"}]}}
                    ]
                }
            ),
            "ANSWER: 5",
        )
        self.assertEqual(_response_text({}), "")

    def test_usage_fields_guards_invalid_and_non_finite_costs(self) -> None:
        self.assertEqual(
            _usage_fields({"usage": {"prompt_tokens": 10, "completion_tokens": 4, "cost": "0.0025"}}),
            (10, 4, 0, 0.0025),
        )
        self.assertEqual(
            _usage_fields({"usage": {"prompt_tokens": 10, "completion_tokens": 4, "cost": ""}}),
            (10, 4, 0, None),
        )
        self.assertEqual(
            _usage_fields({"usage": {"prompt_tokens": 10, "completion_tokens": 4, "cost": "NaN"}}),
            (10, 4, 0, None),
        )


if __name__ == "__main__":
    unittest.main()
