import unittest

from src_test.domain.dice.trusted import parse_expression, percentile_digits, roll_percentile, success_level
from src_test.domain.game.checks import UnsupportedRule
from tests.check_fixtures import SequenceRandom


class TrustedDiceTests(unittest.TestCase):
    def test_expression_preserves_each_die_and_arithmetic_bounds(self):
        expr = parse_expression("2D6+1d3-1")
        self.assertEqual((expr.minimum, expr.maximum), (2, 14))
        value, groups = expr.roll(SequenceRandom(0, 5, 1))
        self.assertEqual(value, 8)
        self.assertEqual(groups[0].values, (1, 6))
        self.assertEqual(groups[1].values, (2,))
        negative = parse_expression("10-2d6")
        self.assertEqual((negative.minimum, negative.maximum), (-2, 8))

    def test_invalid_expression_never_silently_becomes_zero(self):
        for expression in ("", "bad", "0d6", "1d0", "1d1001", "101d6", "50d6+51d6", "1d6max",
                           "1d6*2", "__import__('os')", "1d6/2", "1++2", "1" * 129, "100001"):
            with self.subTest(expression=expression), self.assertRaises(UnsupportedRule):
                parse_expression(expression)

    def test_constant_zero_is_valid_and_uses_no_randomness(self):
        random = SequenceRandom()
        self.assertEqual(parse_expression("0").roll(random), (0, ()))
        self.assertEqual(random.calls, 0)

    def test_fumble_boundary_49_50_and_100(self):
        for target, value, level in ((49, 95, "failure"), (49, 96, "fumble"), (50, 96, "failure"),
                                      (99, 99, "regular"), (99, 100, "fumble"), (150, 100, "fumble"), (1, 1, "critical")):
            self.assertEqual(success_level(value, target), level)

    def test_floor_thresholds_and_difficulty_are_separate_from_grade(self):
        hard = roll_percentile(SequenceRandom(9, 2), 59, "hard")
        self.assertEqual((hard.threshold, hard.level, hard.passed), (29, "hard", True))
        failed_hard = roll_percentile(SequenceRandom(0, 3), 59, "hard")
        self.assertEqual((failed_hard.level, failed_hard.passed), ("regular", False))
        extreme = roll_percentile(SequenceRandom(1, 1), 59, "extreme")
        self.assertEqual((extreme.threshold, extreme.level, extreme.passed), (11, "extreme", True))

    def test_bonus_and_penalty_share_units_and_handle_100_correctly(self):
        bonus = percentile_digits(SequenceRandom(0, 0, 1), bonus=1)
        self.assertEqual(bonus, (10, 0, (0, 1), (100, 10)))
        penalty = percentile_digits(SequenceRandom(0, 0, 1), penalty=1)
        self.assertEqual(penalty[0], 100)
        random = SequenceRandom(4, 2)
        self.assertEqual(percentile_digits(random, bonus=2, penalty=2)[0], 24)
        self.assertEqual(random.calls, 2)

    def test_random_source_cannot_inject_invalid_results(self):
        for value in (-1, 6, True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_expression("1d6").roll(lambda _: value)
        with self.assertRaises(ValueError):
            percentile_digits(lambda _: 10)

    def test_missing_targets_and_unsupported_modifiers_are_rejected(self):
        for target in (0, -1, True):
            with self.assertRaises((UnsupportedRule, ValueError)):
                roll_percentile(SequenceRandom(), target)
        with self.assertRaises(UnsupportedRule):
            percentile_digits(SequenceRandom(), bonus=3)


if __name__ == "__main__":
    unittest.main()
