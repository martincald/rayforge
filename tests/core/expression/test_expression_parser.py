import ast

import pytest

from swiftcut.core.expression import parser


@pytest.fixture
def p() -> parser.ExpressionParser:
    """Provides an instance of the parser."""
    return parser.ExpressionParser()


def test_parse_valid_expression(p):
    """Tests that a valid expression returns an AST object."""
    ast_node = p.parse("width / 2")
    assert ast_node is not None
    assert isinstance(ast_node, ast.AST)


def test_parse_invalid_expression(p):
    """Tests that an invalid expression returns None."""
    assert p.parse("width /") is None
    assert p.parse("10 + * 5") is None


def test_parse_empty_string(p):
    """Tests that an empty string returns None."""
    assert p.parse("") is None
    assert p.parse("   ") is None


def test_get_used_variables_simple(p):
    """Tests variable extraction from a simple expression."""
    ast_node = p.parse("a + b - 10")
    variables = p.get_used_variables(ast_node)
    assert variables == {"a", "b"}


def test_get_used_variables_with_function_call(p):
    """
    Tests extraction from an expression with a function call.
    The function name is correctly identified as a used name.
    """
    ast_node = p.parse("sin(radius * 2)")
    variables = p.get_used_variables(ast_node)
    assert variables == {"sin", "radius"}


def test_get_used_variables_with_repetition(p):
    """Tests that repeated variables appear only once in the resulting set."""
    ast_node = p.parse("x + x*x - 5/x")
    variables = p.get_used_variables(ast_node)
    assert variables == {"x"}


def test_get_used_variables_no_variables(p):
    """Tests an expression with only constants."""
    ast_node = p.parse("100 / (5 - 3)")
    variables = p.get_used_variables(ast_node)
    assert variables == set()


@pytest.mark.parametrize(
    "typed, meant",
    [
        ("80,5", "80.5"),
        (",5", ".5"),
        ("80,", "80."),
        ("-(80,5 + width) * 1,25", "-(80.5 + width) * 1.25"),
        ("sqrt(2) + 0,5", "sqrt(2) + 0.5"),
        ("80.5", "80.5"),
        ("width / 2", "width / 2"),
        ("hypot(3,4) + 0,5", "hypot(3,4) + 0.5"),
        ("dist((0,0), (3,4))", "dist((0,0), (3,4))"),
        ("hypot((3),4)", "hypot((3),4)"),
        ("width, height", "width, height"),
        ("80,5)", "80.5)"),
        ("", ""),
    ],
)
def test_a_decimal_comma_becomes_a_point(typed, meant):
    assert parser.with_decimal_points(typed) == meant
