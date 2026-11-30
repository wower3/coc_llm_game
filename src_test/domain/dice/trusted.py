"""Bounded, pure dice calculations using an injected random source.

Rules: Chaosium game-system wiki + standard character-sheet reference;
50-point fumble boundary/SAN fumble cross-check: Alchemy's CoC guide.
No scene interpretation, logging, legacy database access or eval.
"""

from dataclasses import dataclass
import re
from typing import Callable

from src_test.domain.game.checks import CheckOutcome, DicePlan, DieGroup, PercentilePlan, SanityPlan, UnsupportedRule


@dataclass(frozen=True)
class DiceExpression:
    # sign, count (0 for a literal), faces-or-literal
    terms: tuple[tuple[int, int, int], ...]

    @property
    def minimum(self):
        return sum(sign * ((count if sign > 0 else count * number) if count else number)
                   for sign, count, number in self.terms)

    @property
    def maximum(self):
        return sum(sign * ((count * number if sign > 0 else count) if count else number)
                   for sign, count, number in self.terms)

    def roll(self, randbelow: Callable[[int], int]):
        total, groups = 0, []
        for sign, count, number in self.terms:
            if count:
                draws = tuple(randbelow(number) for _ in range(count))
                if any(type(value) is not int or not 0 <= value < number for value in draws):
                    raise ValueError("random source returned an invalid die")
                values = tuple(value + 1 for value in draws)
                groups.append(DieGroup(sign=sign, faces=number, values=values))
                total += sign * sum(values)
            else:
                total += sign * number
        return total, tuple(groups)


def parse_expression(expression: str) -> DiceExpression:
    if not isinstance(expression, str) or not 1 <= len(expression) <= 128:
        raise UnsupportedRule("invalid dice expression length")
    value = expression.replace(" ", "").lower()
    if not re.fullmatch(r"(?:\d+d\d+|\d+)(?:[+-](?:\d+d\d+|\d+))*", value):
        raise UnsupportedRule("unsupported dice expression")
    parts = re.findall(r"([+-]?)(\d+d\d+|\d+)", value)
    if len(parts) > 20:
        raise UnsupportedRule("too many dice terms")
    terms, dice_count = [], 0
    for operator, term in parts:
        sign = -1 if operator == "-" else 1
        if "d" in term:
            count, faces = map(int, term.split("d"))
            if not 1 <= count <= 100 or not 1 <= faces <= 1000:
                raise UnsupportedRule("dice count or faces out of range")
            dice_count += count
            terms.append((sign, count, faces))
        else:
            number = int(term)
            if number > 100000:
                raise UnsupportedRule("literal out of range")
            terms.append((sign, 0, number))
    if dice_count > 100:
        raise UnsupportedRule("too many dice")
    return DiceExpression(tuple(terms))


def validate_check_plan(plan):
    if isinstance(plan, DicePlan):
        parse_expression(plan.expression)
    elif isinstance(plan, SanityPlan):
        for expression in (plan.success_loss, plan.failure_loss):
            if parse_expression(expression).minimum < 0:
                raise UnsupportedRule("sanity loss cannot have negative outcomes")
    elif isinstance(plan, PercentilePlan) and plan.field.kind == "luck":
        if plan.field.key != "luck" or plan.difficulty != "regular" or plan.bonus or plan.penalty:
            raise UnsupportedRule("this profile only supports unmodified regular Luck rolls")


def percentile_digits(randbelow, bonus: int = 0, penalty: int = 0):
    if any(type(v) is not int or not 0 <= v <= 2 for v in (bonus, penalty)):
        raise UnsupportedRule("bonus and penalty must be 0, 1 or 2")
    net = bonus - penalty
    units = randbelow(10)
    tens = tuple(randbelow(10) for _ in range(1 + abs(net)))
    if any(type(v) is not int or not 0 <= v <= 9 for v in (units, *tens)):
        raise ValueError("random source returned an invalid digit")
    candidates = tuple(100 if tens_digit == 0 and units == 0 else tens_digit * 10 + units for tens_digit in tens)
    value = max(candidates) if net < 0 else min(candidates)
    return value, units, tens, candidates


def success_level(value: int, target: int) -> str:
    if type(value) is not int or not 1 <= value <= 100 or type(target) is not int or target < 0:
        raise ValueError("invalid percentile result or target")
    if value == 100 or (target < 50 and value >= 96):
        return "fumble"
    if value == 1 and target > 0:
        return "critical"
    if value <= target // 5:
        return "extreme"
    if value <= target // 2:
        return "hard"
    if value <= target:
        return "regular"
    return "failure"


def roll_percentile(randbelow, target: int, difficulty="regular", bonus=0, penalty=0) -> CheckOutcome:
    if type(target) is not int or target <= 0:
        raise UnsupportedRule("missing or zero-valued target requires a Keeper decision")
    if difficulty not in ("regular", "hard", "extreme"):
        raise UnsupportedRule("unsupported difficulty")
    value, units, tens, candidates = percentile_digits(randbelow, bonus, penalty)
    level = success_level(value, target)
    threshold = target // {"regular": 1, "hard": 2, "extreme": 5}[difficulty]
    passed = level not in ("fumble", "failure") and (value <= threshold or level == "critical")
    return CheckOutcome(value=value, units=units, tens=tens, candidates=candidates, target=target,
                        threshold=threshold, level=level, passed=passed)
