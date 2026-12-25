"""Sums typed into an amount box, as MMEX allows: numbers with + - * / and
brackets, e.g. "12.50+3*2" or "(80-5)/3".

MMEX hands the text to Lua; this reads the same arithmetic itself, so
nothing typed is ever run as code.
"""

import math
import re

MAX_LENGTH = 100
_TOKENS = re.compile(r'\d+(?:\.\d*)?|\.\d+|[-+*/()]', re.ASCII)  # 0-9 only, as the browser reads it


def is_formula(text) -> bool:
    """Anything with an operator or a bracket. A plain number is not one, nor
    is a negative number."""
    return any(c in '+-*/()' for c in text.lstrip().removeprefix('-'))


def evaluate(text) -> float:
    """The value of `text`, unrounded. Spaces and thousands commas are
    ignored. Raises ValueError when it isn't a sum that can be worked out."""
    text = re.sub(r'[,\s]', '', text or '')
    if not text or len(text) > MAX_LENGTH:
        raise ValueError('empty or too long')
    tokens = _TOKENS.findall(text)
    # "//", "**" and "--" mean something else to Lua; a stray character is a typo.
    if ''.join(tokens) != text or '//' in text or '**' in text or '--' in text:
        raise ValueError('not a sum')
    pos = 0

    def peek():
        return tokens[pos] if pos < len(tokens) else None

    def take():
        nonlocal pos
        token = peek()
        pos += 1
        return token

    def total():
        value = product()
        while peek() in ('+', '-'):
            if take() == '+':
                value += product()
            else:
                value -= product()
        return value

    def product():
        value = signed()
        while peek() in ('*', '/'):
            if take() == '*':
                value *= signed()
            else:
                divisor = signed()
                if divisor == 0:
                    raise ValueError('divides by zero')
                value /= divisor
        return value

    def signed():
        if peek() == '-':
            take()
            return -primary()
        return primary()

    def primary():
        token = take()
        if token == '(':
            value = total()
            if take() != ')':
                raise ValueError('a bracket is not closed')
            return value
        if token is None or token in '+-*/)':
            raise ValueError('a number is missing')
        return float(token)

    value = total()
    if pos != len(tokens) or not math.isfinite(value):
        raise ValueError('not a sum')
    return value
