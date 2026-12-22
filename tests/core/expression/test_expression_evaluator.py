import math

import pytest

from swiftcut.core.expression import evaluator


def test_evaluate_simple_arithmetic():
    """Tests basic math operations without context."""
    assert evaluator.safe_evaluate("10 + 5", {}) == 15.0
    assert evaluator.safe_evaluate("10 * (4 - 2)", {}) == 20.0


def test_evaluate_with_context_variables():
    """Tests evaluation using variables from the context."""
    context = {"width": 100.0, "height": 50}
    assert evaluator.safe_evaluate("width / 2", context) == 50.0
    assert evaluator.safe_evaluate("width + height", context) == 150.0


def test_evaluate_with_math_functions():
    """Tests that standard math functions are available."""
    assert evaluator.safe_evaluate("pi", {}) == pytest.approx(math.pi)
    assert evaluator.safe_evaluate("sin(pi / 2)", {}) == pytest.approx(1.0)
    assert evaluator.safe_evaluate("sqrt(16)", {}) == 4.0


def test_evaluate_empty_string():
    """An empty string should evaluate to 0.0."""
    assert evaluator.safe_evaluate("", {}) == 0.0


def test_evaluate_context_overrides_math():
    """Tests that context variables take precedence over built-in math."""
    context = {"pi": 3.0, "sin": 10}
    assert evaluator.safe_evaluate("pi", context) == 3.0
    assert evaluator.safe_evaluate("sin * 2", context) == 20.0


def test_evaluate_raises_value_error_on_failure():
    """Ensures that evaluation failures raise a `ValueError`."""
    # Syntax error
    with pytest.raises(ValueError, match="Invalid expression"):
        evaluator.safe_evaluate("10 + * 5", {})

    # Unknown variable
    with pytest.raises(ValueError, match="Invalid expression"):
        evaluator.safe_evaluate("width + 5", {})

    # Type error
    with pytest.raises(ValueError, match="Invalid expression"):
        evaluator.safe_evaluate("'a' + 5", {})


def test_evaluate_prevents_builtin_access():
    """
    Crucially, tests that `eval` is properly sandboxed and cannot access
    dangerous built-in functions.
    """
    with pytest.raises(ValueError, match="Invalid expression"):
        evaluator.safe_evaluate("__import__('os')", {})

    with pytest.raises(ValueError, match="Invalid expression"):
        evaluator.safe_evaluate("open('file.txt')", {})


@pytest.mark.parametrize(
    "expression",
    [
        "().__class__.__base__.__subclasses__()",
        "(lambda: 1)()",
        "[x for x in (1, 2)][0]",
        "(x for x in []).gi_frame",
        "__builtins__",
        "pi.real",
        "max(**{'a': 1})",
        "1 + " * 400 + "1",
    ],
)
def test_more_than_a_formula_is_refused(expression):
    """Expressions come from sketch files (REVIEW-0.1.1 F-05)."""
    with pytest.raises(ValueError, match="Invalid expression"):
        evaluator.safe_evaluate(expression, {})


def test_formulas_with_calls_and_comparisons_still_evaluate():
    context = {"a": 3.0, "b": 4.0}
    assert evaluator.safe_evaluate("hypot(a, b) if a < b else 0", context) == 5
    assert evaluator.safe_evaluate("floor(a / b) - -1", context) == 1.0


@pytest.mark.parametrize(
    "expression, value",
    [
        ("2**3", 8),
        ("10**2", 100),
        ("2**0.5", math.sqrt(2)),
        ("2**3**2", 512),
        ("a**2 + b**2", 25),
        ("-a**2", -9),
        ("2**-1", 0.5),
        ("10**300", 1e300),
        ("sqrt(a**2 + b**2) / 2**2", 1.25),
        ("1**10**9", 1),
        ("(-1)**10**9", 1),
        ("0**10**9", 0),
    ],
)
def test_ordinary_powers_evaluate(expression, value):
    context = {"a": 3.0, "b": 4.0}
    assert evaluator.safe_evaluate(expression, context) == value


@pytest.mark.parametrize(
    "expression",
    ["9**9**9", "(-9)**9**9", "a**a**a", "2**20000", "sqrt(9**9**9)"],
)
def test_a_power_without_end_is_refused(expression):
    with pytest.raises(ValueError, match="too large"):
        evaluator.safe_evaluate(expression, {"a": 9})


@pytest.mark.parametrize("name", ["_power", "_power(2, 3)"])
def test_the_power_helper_is_no_name_in_a_formula(name):
    with pytest.raises(ValueError, match="Invalid expression"):
        evaluator.safe_evaluate(name, {})


def test_a_long_sum_is_worked_out():
    """As long as an expression may be; Python itself reads it."""
    assert evaluator.safe_evaluate("+".join(["1"] * 400), {}) == 400


def test_a_long_sum_with_a_power_is_worked_out():
    """A sketch kept its old size when its formula was refused."""
    total = "+".join(["1"] * 400) + "+2**2"
    assert evaluator.safe_evaluate(total, {}) == 404


@pytest.mark.parametrize(
    ("formula", "value"),
    [("3**2**2", 81), ("(1+2)**2+sqrt(2**4)", 13), ("-2**2", -4)],
)
def test_powers_in_powers_are_worked_out(formula, value):
    assert evaluator.safe_evaluate(formula, {}) == value
