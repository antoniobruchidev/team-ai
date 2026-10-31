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
MAX_DEPTH = 100
MAX_ROUND_DIGITS = 400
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
    _check(tree.body, 0)
    return tree


def _check(node: ast.AST, depth: int) -> None:
    """Refuse every node outside the grammar. Names are not checked here."""
    if depth > MAX_DEPTH:
        raise _fail(f"nested too deep (limit {MAX_DEPTH})")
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
            _check(f.value, depth + 1)
        else:
            raise _fail("only the allowed functions and dict.get can be called")
        for a in node.args:
            _check(a, depth + 1)
        for k in node.keywords:
            _check(k.value, depth + 1)
        return
    elif not isinstance(node, (ast.BoolOp, ast.Slice)):
        raise _fail(f"{type(node).__name__} is not allowed")
    for child in ast.iter_child_nodes(node):
        if not isinstance(child, (ast.operator, ast.unaryop, ast.cmpop, ast.boolop, ast.expr_context)):
            _check(child, depth + 1)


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


_SCALARS = (int, float, str, bool, type(None))


class _Ctx:
    """Variables plus the weight of every container this expression built.

    A container's weight counts every element at every depth, a shared reference each
    time it appears. Containers that came from the node's inputs are exempt: they weigh
    1 plus their length, however deep they go.
    """

    def __init__(self, env: dict) -> None:
        self.env = env
        self.weights: dict[int, int] = {}
        self.keep: list = []  # keeps built objects alive so their ids are not reused

    def weight(self, v: Any) -> int:
        if isinstance(v, (list, tuple, dict, set, frozenset)):
            return self.weights.get(id(v)) or 1 + len(v)
        return 1

    def built(self, v: Any, weight: int) -> Any:
        if weight > MAX_ITEMS:
            raise _fail(f"result is heavier than {MAX_ITEMS} items")
        self.weights[id(v)] = weight
        self.keep.append(v)
        return v


def _scalar_only(seq: Any) -> bool:
    return all(type(i) in _SCALARS for i in seq)


def _binop(ctx: _Ctx, op: type, a: Any, b: Any) -> Any:
    _wide(a, b)
    if op is ast.Mult:
        for seq, n in ((a, b), (b, a)):
            if isinstance(seq, (str, list, tuple)) and isinstance(n, int):
                if n <= 0:
                    break
                if len(seq) * n > MAX_ITEMS:
                    raise _fail(f"result would be longer than {MAX_ITEMS} items")
                if not isinstance(seq, str):
                    if not _scalar_only(seq):
                        raise _fail("only a list of plain values can be repeated")
                    return ctx.built(seq * n, 1 + len(seq) * n)
    elif op is ast.Mod and isinstance(a, (str, bytes)):
        raise _fail("string formatting is not allowed")
    result = _size(_BIN[op](a, b))
    if op is ast.Add and isinstance(result, (list, tuple)):
        return ctx.built(result, ctx.weight(a) + ctx.weight(b) - 1)
    if op is ast.Mult and isinstance(result, (list, tuple)):
        return ctx.built(result, 1)
    return result


def _index(v: Any) -> Any:
    if v is not None and (isinstance(v, bool) or not isinstance(v, int)):
        raise _fail("slice bounds must be integers")
    return v


def _ev(node: ast.AST, ctx: _Ctx) -> Any:
    env = ctx.env
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        if node.id not in env:
            raise _fail(f"unknown name {node.id}")
        return env[node.id]
    if isinstance(node, (ast.List, ast.Tuple)):
        items = [_ev(e, ctx) for e in node.elts]
        out: Any = items if isinstance(node, ast.List) else tuple(items)
        return ctx.built(out, 1 + sum(ctx.weight(i) for i in items))
    if isinstance(node, ast.Dict):
        out = {}
        for k, v in zip(node.keys, node.values):
            out[_ev(k, ctx)] = _ev(v, ctx)
        return ctx.built(out, 1 + sum(ctx.weight(x) for kv in out.items() for x in kv))
    if isinstance(node, ast.BoolOp):
        is_and = isinstance(node.op, ast.And)
        result: Any = None
        for v in node.values:
            result = _ev(v, ctx)
            if bool(result) != is_and:
                break
        return result
    if isinstance(node, ast.UnaryOp):
        v = _ev(node.operand, ctx)
        _wide(v)
        return _UNARY[type(node.op)](v)
    if isinstance(node, ast.BinOp):
        return _binop(ctx, type(node.op), _ev(node.left, ctx), _ev(node.right, ctx))
    if isinstance(node, ast.Compare):
        left = _ev(node.left, ctx)
        for op, right_node in zip(node.ops, node.comparators):
            right = _ev(right_node, ctx)
            if not _CMP[type(op)](left, right):
                return False
            left = right
        return True
    if isinstance(node, ast.Subscript):
        target = _ev(node.value, ctx)
        sl = node.slice
        if isinstance(sl, ast.Slice):
            key: Any = slice(
                *(_index(_ev(p, ctx)) if p is not None else None for p in (sl.lower, sl.upper))
            )
        else:
            key = _ev(sl, ctx)
        result = _size(target[key])
        if isinstance(sl, ast.Slice) and isinstance(result, (list, tuple)) and id(target) in ctx.weights:
            return ctx.built(result, ctx.weights[id(target)])
        return result
    if isinstance(node, ast.Call):
        args = [_ev(a, ctx) for a in node.args]
        f = node.func
        if isinstance(f, ast.Attribute):
            target = _ev(f.value, ctx)
            if type(target) is not dict:
                raise _fail(".get works on dicts only")
            return _size(target.get(*args))
        kwargs = {k.arg: _ev(k.value, ctx) for k in node.keywords}
        _wide(*args, *kwargs.values())
        if f.id == "round":
            digits = kwargs.get("ndigits", args[1] if len(args) > 1 else None)
            if isinstance(digits, int) and abs(digits) > MAX_ROUND_DIGITS:
                raise _fail(f"round digits must be between -{MAX_ROUND_DIGITS} and {MAX_ROUND_DIGITS}")
        return _size(_ALLOWED[f.id](*args, **kwargs))
    raise _fail(f"{type(node).__name__} is not allowed")


def eval_expr(expr: str, variables: dict) -> Any:
    try:
        return _ev(_parse(expr).body, _Ctx(variables))
    except NodeError:
        raise
    except Exception as e:  # runtime errors, RecursionError and MemoryError included
        raise _fail(str(e) or type(e).__name__) from e
