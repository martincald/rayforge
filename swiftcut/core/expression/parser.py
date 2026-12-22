import ast
import re

# A name or a closing parenthesis before "(" makes it a function's.
_CALLED = re.compile(r"[\w)]\s*$")


def with_decimal_points(expression: str) -> str:
    """
    The expression with a point for each decimal comma, for a region that
    writes 80,5. The commas between a function's arguments stay: hypot(3,4).
    """
    text = list(expression)
    calls: list[bool] = []
    for i, char in enumerate(expression):
        if char == "(":
            calls.append(_CALLED.search(expression[:i]) is not None)
        elif char == ")" and calls:
            calls.pop()
        elif char == "," and not any(calls):
            beside = expression[max(i - 1, 0) : i + 2]
            if any(c.isdigit() for c in beside):
                text[i] = "."
    return "".join(text)


class ExpressionParser:
    """
    Parses an expression string into an Abstract Syntax Tree (AST) and
    extracts information like used variable names.
    """

    def parse(self, expression: str) -> ast.AST | None:
        """
        Parses an expression string into an AST object.

        Args:
            expression: The string to parse.

        Returns:
            The root ast.AST node if parsing is successful, otherwise None.
        """
        if not expression:
            return None
        try:
            return ast.parse(expression, mode="eval")
        except (SyntaxError, ValueError):
            return None

    def get_used_variables(self, ast_node: ast.AST) -> set[str]:
        """
        Traverses a parsed AST to find all names used as variables or
          functions.

        Args:
            ast_node: The root of the AST to traverse.

        Returns:
            A set of all unique names found in the expression.
        """

        class VariableVisitor(ast.NodeVisitor):
            def __init__(self):
                self.names = set()

            def visit_Name(self, node: ast.Name):
                self.names.add(node.id)
                self.generic_visit(node)

        visitor = VariableVisitor()
        visitor.visit(ast_node)
        return visitor.names
