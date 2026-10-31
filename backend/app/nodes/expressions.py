"""Condition, Loop and Guard expressions, evaluated from the parse tree, never with eval.

Only the node kinds listed in `_check` are walked; anything else is refused. Values that
can grow are size-checked after every operation, and a repetition is refused before it
is built.
"""

from __future__ import annotations

import ast
import operator
from typing import Any

from app.nodes.base import NodeError

MAX_SOURCE = 2000
MAX_ITEMS = 100_000  # characters in a string, items in a list, tuple or dict
MAX_INT = 10**100
_MAX_INT_BITS = 400  # operands wider than this are refused before the sum or product runs

_ALLOWED = {
    fn.__name__: fn for fn in (abs, min, max, len, round, str, int, float, bool, any, all)
}

_BIN = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg, ast.Not: operator.not_}
_CMP = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
}


def _fail(msg: str) -> NodeError:
    return NodeError(f"expression error: {msg}")


def _parse(expr: str) -> ast.Expression:
    if not isinstance(expr, str):
        raise _fail("expression must be text")
    if len(expr) > MAX_SOURCE:
        raise _fail(f"expression is longer than {MAX_SOURCE} characters")
    try:
        tree = ast.parse(expr.strip(), mode="eval")
    except (SyntaxError, ValueError, RecursionError, MemoryError) as e:
        raise _fail(getattr(e, "msg", None) or "invalid syntax") from e
    _check(tree.body)
    return tree


def _check(node: ast.AST) -> None:
    """Refuse every node outside the grammar. Names are not checked here."""
    if isinstance(node, ast.Constant):
        if node.value is Ellipsis or isinstance(node.value, (bytes, complex)):
            raise _fail("this kind of literal is not allowed")
    elif isinstance(node, ast.Name):
        if node.id.startswith("__"):
            raise _fail(f"name {node.id} is not allowed")
    elif isinstance(node, (ast.List, ast.Tuple)):
        if any(isinstance(e, ast.Starred) for e in node.elts):
            raise _fail("starred values are not allowed")
    elif isinstance(node, ast.Dict):
        if any(k is None for k in node.keys):
            raise _fail("'**' is not allowed")
    elif isinstance(node, ast.BinOp):
        if type(node.op) not in _BIN:
            raise _fail(f"operator {type(node.op).__name__} is not allowed")
    elif isinstance(node, ast.UnaryOp):
        if type(node.op) not in _UNARY:
            raise _fail("this operator is not allowed")
    elif isinstance(node, ast.Compare):
        if any(type(o) not in _CMP for o in node.ops):
            raise _fail("this comparison is not allowed")
    elif isinstance(node, ast.Subscript):
        sl = node.slice
        if isinstance(sl, ast.Slice) and sl.step is not None:
            raise _fail("slices with a step are not allowed")
    elif isinstance(node, ast.Call):
        if any(isinstance(a, ast.Starred) for a in node.args) or any(
            k.arg is None for k in node.keywords
        ):
            raise _fail("starred arguments are not allowed")
        f = node.func
        if isinstance(f, ast.Name):
            if f.id not in _ALLOWED:
                raise _fail(f"function {f.id} is not allowed")
        elif isinstance(f, ast.Attribute) and f.attr == "get":
            if node.keywords or not 1 <= len(node.args) <= 2:
                raise _fail(".get takes one or two arguments")
            _check(f.value)
        else:
            raise _fail("only the allowed functions and dict.get can be called")
        for a in node.args:
            _check(a)
        for k in node.keywords:
            _check(k.value)
        return
    elif not isinstance(node, (ast.BoolOp, ast.Slice)):
        raise _fail(f"{type(node).__name__} is not allowed")
    for child in ast.iter_child_nodes(node):
        if not isinstance(child, (ast.operator, ast.unaryop, ast.cmpop, ast.boolop, ast.expr_context)):
            _check(child)


def check_expr(expr: str) -> str | None:
    """The grammar error for an expression, or None. Names are only known at run time."""
    try:
        _parse(expr)
    except NodeError as e:
        return str(e)
    return None


def _size(v: Any) -> Any:
    if isinstance(v, bool):
        return v
    if isinstance(v, (str, list, tuple, dict)):
        if len(v) > MAX_ITEMS:
            raise _fail(f"result is longer than {MAX_ITEMS} items")
    elif isinstance(v, int):
        if abs(v) > MAX_INT:
            raise _fail("integer is larger than 10**100")
    return v


def _wide(*vals: Any) -> None:
    for v in vals:
        if isinstance(v, int) and v.bit_length() > _MAX_INT_BITS:
            raise _fail("integer is larger than 10**100")


def _binop(op: type, a: Any, b: Any) -> Any:
    _wide(a, b)
    if op is ast.Mult:
        for seq, n in ((a, b), (b, a)):
            if isinstance(seq, (str, list, tuple)) and isinstance(n, int):
                if len(seq) * max(n, 0) > MAX_ITEMS:
                    raise _fail(f"result would be longer than {MAX_ITEMS} items")
    elif op is ast.Mod and isinstance(a, (str, bytes)):
        raise _fail("string formatting is not allowed")
    return _size(_BIN[op](a, b))


def _index(v: Any) -> Any:
    if v is not None and (isinstance(v, bool) or not isinstance(v, int)):
        raise _fail("slice bounds must be integers")
    return v


def _ev(node: ast.AST, env: dict) -> Any:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        if node.id not in env:
            raise _fail(f"unknown name {node.id}")
        return env[node.id]
    if isinstance(node, ast.List):
        return [_ev(e, env) for e in node.elts]
    if isinstance(node, ast.Tuple):
        return tuple(_ev(e, env) for e in node.elts)
    if isinstance(node, ast.Dict):
        return {_ev(k, env): _ev(v, env) for k, v in zip(node.keys, node.values)}
    if isinstance(node, ast.BoolOp):
        is_and = isinstance(node.op, ast.And)
        result: Any = None
        for v in node.values:
            result = _ev(v, env)
            if bool(result) != is_and:
                break
        return result
    if isinstance(node, ast.UnaryOp):
        v = _ev(node.operand, env)
        _wide(v)
        return _UNARY[type(node.op)](v)
    if isinstance(node, ast.BinOp):
        return _binop(type(node.op), _ev(node.left, env), _ev(node.right, env))
    if isinstance(node, ast.Compare):
        left = _ev(node.left, env)
        for op, right_node in zip(node.ops, node.comparators):
            right = _ev(right_node, env)
            if not _CMP[type(op)](left, right):
                return False
            left = right
        return True
    if isinstance(node, ast.Subscript):
        target = _ev(node.value, env)
        sl = node.slice
        if isinstance(sl, ast.Slice):
            key: Any = slice(
                *(_index(_ev(p, env)) if p is not None else None for p in (sl.lower, sl.upper))
            )
        else:
            key = _ev(sl, env)
        return _size(target[key])
    if isinstance(node, ast.Call):
        args = [_ev(a, env) for a in node.args]
        f = node.func
        if isinstance(f, ast.Attribute):
            target = _ev(f.value, env)
            if not isinstance(target, dict):
                raise _fail(".get works on dicts only")
            return _size(target.get(*args))
        kwargs = {k.arg: _ev(k.value, env) for k in node.keywords}
        _wide(*args, *kwargs.values())
        return _size(_ALLOWED[f.id](*args, **kwargs))
    raise _fail(f"{type(node).__name__} is not allowed")


def eval_expr(expr: str, variables: dict) -> Any:
    try:
        return _ev(_parse(expr).body, variables)
    except NodeError:
        raise
    except Exception as e:  # runtime errors, RecursionError and MemoryError included
        raise _fail(str(e) or type(e).__name__) from e
