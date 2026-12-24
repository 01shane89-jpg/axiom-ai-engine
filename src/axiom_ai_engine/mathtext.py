"""Maths in an answer, shown as plain symbols instead of LaTeX code.

The 9B often writes sums as LaTeX ($12352123 \\times 2348 \\times Y$). The pages show text as
text, never as HTML or a maths renderer, so that came out as raw code on screen and was read
aloud as "dollar backslash times". Here the common commands become their symbols and the $
marks go. Money stays as it is: "$5 and $10" has no maths in it."""

from __future__ import annotations

import re

SYMBOLS = {
    "times": "×", "cdot": "·", "div": "÷", "pm": "±", "mp": "∓", "le": "≤", "leq": "≤", "ge": "≥", "geq": "≥",
    "neq": "≠", "ne": "≠", "approx": "≈", "sim": "~", "infty": "∞", "pi": "π", "alpha": "α", "beta": "β",
    "gamma": "γ", "delta": "δ", "Delta": "Δ", "theta": "θ", "lambda": "λ", "mu": "μ", "sigma": "σ", "Sigma": "Σ",
    "sum": "Σ", "rightarrow": "→", "to": "→", "leftarrow": "←", "Rightarrow": "⇒", "degree": "°", "circ": "°",
    "ldots": "…", "dots": "…", "cdots": "…", "quad": " ", "qquad": " ", "left": "", "right": "",
}
_COMMAND = re.compile(r"\\([A-Za-z]+)")
_FRAC = re.compile(r"\\[dt]?frac\{([^{}]*)\}\{([^{}]*)\}")
_SQRT = re.compile(r"\\sqrt\{([^{}]*)\}")
_TEXT = re.compile(r"\\(?:text|mathrm|mathbf|mathit|operatorname|textbf)\{([^{}]*)\}")
_BLOCKS = (re.compile(r"\$\$(.+?)\$\$", re.S), re.compile(r"\\\[(.+?)\\\]", re.S), re.compile(r"\\\((.+?)\\\)", re.S))
_INLINE = re.compile(r"(?<![\\\w])\$([^$\n]{1,300}?)\$(?!\d)")
_CODE = re.compile(r"(```.*?```|`[^`\n]*`)", re.S)


def _convert(inner: str) -> str:
    text = _TEXT.sub(r"\1", inner)
    for _ in range(3):  # nested fractions, a few levels
        text = _FRAC.sub(lambda m: f"{_group(m.group(1))}/{_group(m.group(2))}", text)
    text = _SQRT.sub(lambda m: f"√{_group(m.group(1))}", text)
    text = _COMMAND.sub(lambda m: SYMBOLS.get(m.group(1), m.group(0)), text)
    text = re.sub(r"\\[,;:! ]", " ", text).replace("\\%", "%").replace("\\$", "$")
    text = text.replace("{", "").replace("}", "")
    return re.sub(r"\s+", " ", text).strip()


def _group(part: str) -> str:
    part = part.strip()
    return part if re.fullmatch(r"[\w.]+", part) else f"({part})"


def _looks_like_maths(inner: str) -> bool:
    inner = inner.strip()
    if not inner:
        return False
    return bool(re.search(r"\\[A-Za-z]", inner) or re.fullmatch(r"[A-Za-z]", inner) or re.search(r"[\^_]", inner)
                or re.fullmatch(r"[A-Za-z0-9 .,+\-*/=()]+", inner) and re.search(r"[A-Za-z]", inner) and re.search(r"[=+\-*/]", inner))


def plain_maths(text: str) -> str:
    """LaTeX maths in prose as plain symbols. Code blocks and inline code are left exactly as written."""
    if "$" not in text and "\\" not in text:
        return text
    pieces = _CODE.split(text)
    for index in range(0, len(pieces), 2):
        piece = pieces[index]
        for block in _BLOCKS:
            piece = block.sub(lambda m: _convert(m.group(1)), piece)
        piece = _INLINE.sub(lambda m: _convert(m.group(1)) if _looks_like_maths(m.group(1)) else m.group(0), piece)
        pieces[index] = piece
    return "".join(pieces)


# ---- exact arithmetic for the calculate tool ----------------------------------------
import ast
import operator
from decimal import Decimal, InvalidOperation, getcontext

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow}
MAX_DIGITS = 200


class CalcError(ValueError):
    pass


def calculate(expression: str) -> str:
    """An arithmetic expression worked out exactly: + - * / // % ** and brackets, on numbers only.

    The model multiplies large numbers unreliably, so sums go here instead of being guessed.
    Nothing is run: the expression is parsed and only those operators on number literals are allowed."""
    text = str(expression or "").strip()
    text = text.replace("×", "*").replace("·", "*").replace("÷", "/").replace("−", "-").replace("^", "**").replace(",", "")
    text = re.sub(r"(?<=\d)\s*x\s*(?=[\d(])", "*", text)
    if not text or len(text) > 300:
        raise CalcError("Give a sum of up to 300 characters, using numbers and + - * / ** % and brackets.")
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError:
        raise CalcError("That isn't a sum I can work out: use numbers and + - * / ** % and brackets only.") from None
    getcontext().prec = 60

    def value(node: ast.AST) -> Decimal:
        if isinstance(node, ast.Expression):
            return value(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return Decimal(str(node.value))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            inner = value(node.operand)
            return inner if isinstance(node.op, ast.UAdd) else -inner
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            left, right = value(node.left), value(node.right)
            if isinstance(node.op, ast.Pow) and (abs(right) > 1000 or right != right.to_integral_value() and left < 0):
                raise CalcError("That power is too big to work out.")
            try:
                result = _OPS[type(node.op)](left, right)
            except (ZeroDivisionError, InvalidOperation):
                raise CalcError("That sum divides by zero.") from None
            if result.adjusted() > MAX_DIGITS:
                raise CalcError("The answer has more than 200 digits.")
            return result
        raise CalcError("Only numbers and + - * / ** % and brackets can be used: no names, letters or functions.")

    result = value(tree)
    if result == result.to_integral_value():
        return f"{int(result):,}"
    return f"{result.normalize():,f}".rstrip("0").rstrip(".") if abs(result) < Decimal(10) ** 30 else f"{result:.15g}"
