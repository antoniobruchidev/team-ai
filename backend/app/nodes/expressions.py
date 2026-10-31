"""Condition, Loop and Guard expressions, evaluated from the parse tree, never with eval.

Only the node kinds listed in `_check` are walked; anything else is refused. Values that
can grow are size-checked after every operation, and a repetition is refused before it
is built. Every operation whose time grows with its operands is charged their length
against a work budget before it runs, so the expression text cannot repeat a pass over a
large input (see `_Ctx.charge`).
"""

from __future__ import annotations

import ast
import itertools
import operator
from typing import Any

from app.nodes.base import NodeError

MAX_SOURCE = 2000
MAX_DEPTH = 100
MAX_ROUND_DIGITS = 400
MAX_ITEMS = 100_000  # characters in a string, items in a list, tuple or dict
MAX_INT = 10**100
_MAX_INT_BITS = 400  # operands wider than this are refused before the sum or product runs
MIN_WORK = 1_000_000  # steps every evaluation may spend, whatever its inputs
MAX_INPUT_SIZE = 64_000_000  # a node output line is at most 64 MB
_MAX_COST = 2 * MAX_INPUT_SIZE  # no single operand is measured past this
_MAX_COST_DEPTH = 10_000  # Python's own comparisons stop at about 1000 levels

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
        if type(node.value) is int and abs(node.value) > MAX_INT:
            raise _fail("integer is larger than 10**100")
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


def _int_weight(v: int) -> int:
    return 1 + v.bit_length() // 3  # at least its digit count, which is bit_length / 3.32


def _str_weight(v: str) -> int:
    """1 plus its length; ten per character when repr could escape or double a character.

    A string at or past the cap is over it whatever its characters, so it is never scanned:
    each scan reads fewer than MAX_ITEMS characters.
    """
    n = len(v)
    if n >= MAX_ITEMS:
        return 1 + n
    if v.isprintable() and "\\" not in v and "'" not in v and '"' not in v:
        return 1 + n
    return 1 + 10 * n


_FLOAT_WEIGHT = 25  # repr(float) is at most 24 characters: -1.2345678901234567e-308
_WORD_WEIGHT = 5  # True, False, None
_CONTAINERS = (list, tuple, dict, set, frozenset)
_HEAVY = (str, *_CONTAINERS)  # values whose operations cost time in their length
_END = object()


def _deep_cost(root: Any) -> int:
    """Entries of a container at every depth plus the length of every string in it.

    Walked one level at a time with map/compress/chain, so the loop over the elements runs
    in C: a flat list costs one scan of its element types, a nested one about what
    json.loads of the same data takes. A container that holds itself grows the total every
    level and is refused at the depth limit.
    """
    total = 0
    level = [root]
    for _ in range(_MAX_COST_DEPTH):
        if not level:
            return total
        total += sum(map(len, level))
        if total > _MAX_COST:
            raise _fail(f"too much work (limit {_MAX_COST} steps)")
        kinds = set(map(type, level))
        if all(issubclass(t, dict) for t in kinds):
            dicts, others = level, []
        elif not any(issubclass(t, dict) for t in kinds):
            dicts, others = [], level
        else:
            dicts = [x for x in level if isinstance(x, dict)]
            others = [x for x in level if not isinstance(x, dict)]

        def children(dicts: list = dicts, others: list = others) -> Any:
            return itertools.chain(
                itertools.chain.from_iterable(others),
                itertools.chain.from_iterable(dicts),
                itertools.chain.from_iterable(map(dict.values, dicts)),
            )

        found = set(map(type, children()))
        if not any(issubclass(t, _HEAVY) for t in found):
            return total  # only scalars below: one scan, nothing copied
        kids = list(children())
        types = list(map(type, kids))
        strs = {t for t in found if issubclass(t, str)}
        conts = {t for t in found if issubclass(t, _CONTAINERS)}
        if strs:
            total += sum(map(len, itertools.compress(kids, map(strs.__contains__, types))))
        level = list(itertools.compress(kids, map(conts.__contains__, types))) if conts else []
        del kids, types
    raise _fail(f"value is nested deeper than {_MAX_COST_DEPTH} levels")


class _Ctx:
    """Variables plus the weight of every container this expression built.

    A container's weight counts every element at every depth, a shared reference each
    time it appears, and a string as 1 plus its length. Since every container the
    expression builds is held to the cap when it is created, and the weight is an upper
    bound on the length of its text (an int weighs its digits, rounded up; a float 25; True,
    False and None 5; a string ten per character when `repr` could escape it), `str()` and
    the other functions
    never receive a built value whose text could run past about the cap.
    An input container is weighed (once, with an early stop at the cap) only when the
    expression places it in a container or adds it to one; using it on its own costs
    nothing, so `len(value)` on a long input works. No weighing reads more than about the
    cap: a string at the cap is not scanned, scanned strings are cached, and every sum
    stops as soon as it passes the cap.
    """

    def __init__(self, env: dict) -> None:
        self.env = env
        self.weights: dict[int, int] = {}
        self.keep: list = []  # keeps built objects alive so their ids are not reused
        self.costs: dict[int, int] = {}
        self.work = 0
        self.inputs_walked = False
        top = sum(len(v) for v in env.values() if isinstance(v, (str, list, tuple, dict)))
        self.budget = self._budget(top)

    @staticmethod
    def _budget(total_input: int) -> int:
        return max(MIN_WORK, 2 * min(total_input, MAX_INPUT_SIZE))

    def charge(self, steps: int) -> None:
        """Spend steps of the budget, refusing before the operation that would exceed it.

        The budget is max(MIN_WORK, 2 x the total input size): one or two full passes over
        the largest input fit, a pass repeated by the expression text does not. The size of
        an input starts as its top-level length (O(1)); the first time a charge would run
        past the budget, each input is measured at every depth once (`cost`, cached) and the
        budget is recomputed from that, so two passes over a nested input fit as well.
        """
        if self.work + steps > self.budget and not self.inputs_walked:
            self.inputs_walked = True
            total = sum(self.cost(x) for x in self.env.values() if isinstance(x, _HEAVY))
            self.budget = max(self.budget, self._budget(total))
        if self.work + steps > self.budget:
            raise _fail(f"too much work (limit {self.budget} steps)")
        self.work += steps

    def cost(self, v: Any) -> int:
        """Steps an operation walking v can take: a string's length, a container's entries at
        every depth plus the length of every string among them, 1 for anything else.

        Measuring takes about as long as the operation it is charged for, so it is not
        charged itself; each container is measured once per evaluation.
        """
        if isinstance(v, str):
            return len(v)
        if isinstance(v, _CONTAINERS):
            c = self.costs.get(id(v))
            if c is None:
                c = self.costs[id(v)] = _deep_cost(v)
                self.keep.append(v)
            return c
        if type(v) is int:
            return 1 + v.bit_length() // 64
        return 1

    def weight(self, v: Any) -> int:
        if isinstance(v, _CONTAINERS):
            return self.weights.get(id(v)) or self._deep(v)
        return self._scalar(v)

    def _scalar(self, v: Any) -> int:
        t = type(v)
        if t is bool or v is None:
            return _WORD_WEIGHT
        if t is int:
            return _int_weight(v)
        if t is float:
            return _FLOAT_WEIGHT
        if isinstance(v, str):
            if len(v) >= MAX_ITEMS:
                return 1 + len(v)
            w = self.weights.get(id(v))
            if w is None:
                w = self.weights[id(v)] = _str_weight(v)
                self.keep.append(v)
            return w
        return 1

    def _deep(self, root: Any) -> int:
        """Weigh an input container, reading at most about MAX_ITEMS entries."""
        total = 0
        stack = [iter((root,))]
        while stack:
            x = next(stack[-1], _END)
            if x is _END:
                stack.pop()
                continue
            if isinstance(x, _CONTAINERS):
                if id(x) in self.weights:
                    total += self.weights[id(x)]
                else:
                    total += 1
                    stack.append(itertools.chain.from_iterable(x.items()) if isinstance(x, dict) else iter(x))
            else:
                total += self._scalar(x)
            if total > MAX_ITEMS:
                raise _fail(f"value is heavier than {MAX_ITEMS} items")
        self.weights[id(root)] = total
        self.keep.append(root)
        return total

    def total(self, vals: Any) -> int:
        """1 plus the weight of each value, stopping as soon as it passes the cap."""
        total = 1
        for v in vals:
            total += self.weight(v)
            if total > MAX_ITEMS:
                raise _fail(f"result is heavier than {MAX_ITEMS} items")
        return total

    def built(self, v: Any, weight: int) -> Any:
        if weight > MAX_ITEMS:
            raise _fail(f"result is heavier than {MAX_ITEMS} items")
        self.weights[id(v)] = weight
        self.keep.append(v)
        return v


def _collect(into: list, vals: Any) -> Any:
    """Yield each value as it is evaluated, keeping it, so a sum can stop the evaluation."""
    for v in vals:
        into.append(v)
        yield v


def _scalar_only(seq: Any) -> bool:
    return all(type(i) in _SCALARS for i in seq)


def _compare_cost(ctx: _Ctx, op: type, a: Any, b: Any) -> int:
    if op in (ast.In, ast.NotIn):
        if isinstance(b, (dict, set, frozenset)):
            return ctx.cost(a)  # one hash of the needle
        if isinstance(b, str):
            return ctx.cost(a) + len(b)
        if isinstance(b, (list, tuple)):
            # a scalar needle is O(1) against each element, a string or container is not
            return ctx.cost(a) + (ctx.cost(b) if isinstance(a, _HEAVY) else len(b))
        return ctx.cost(a) + 1
    if isinstance(a, _HEAVY) and isinstance(b, _HEAVY):
        return ctx.cost(a) + ctx.cost(b)
    return (1 if isinstance(a, _HEAVY) else ctx.cost(a)) + (1 if isinstance(b, _HEAVY) else ctx.cost(b))


def _call_cost(ctx: _Ctx, name: str, args: list, kwargs: dict) -> int:
    if name in ("len", "bool"):
        return 1
    if name in ("any", "all"):  # one truth test per element
        return sum(len(a) if isinstance(a, _HEAVY) else 1 for a in args)
    if name == "str" and len(args) == 1 and type(args[0]) is str:
        return 1  # handed back as it is
    # min, max, str, int, float, round, abs: walk their arguments
    return sum(ctx.cost(a) for a in args) + sum(ctx.cost(v) for v in kwargs.values())


def _binop(ctx: _Ctx, op: type, a: Any, b: Any) -> Any:
    _wide(a, b)
    ctx.charge(_binop_cost(op, a, b))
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
                    # charged before it is built, strings by length
                    total = 1 + n * (ctx.weight(seq) - 1)
                    if total > MAX_ITEMS:
                        raise _fail(f"result would be heavier than {MAX_ITEMS} items")
                    return ctx.built(seq * n, total)
    elif op is ast.Mod and isinstance(a, (str, bytes)):
        raise _fail("string formatting is not allowed")
    elif op is ast.Add and isinstance(a, (str, list, tuple)) and type(a) is type(b):
        if len(a) + len(b) > MAX_ITEMS:  # refused before the copy is made
            raise _fail(f"result would be longer than {MAX_ITEMS} items")
    result = _size(_BIN[op](a, b))
    if op is ast.Add and isinstance(result, (list, tuple)):
        return ctx.built(result, ctx.weight(a) + ctx.weight(b) - 1)  # each is within the cap
    if op is ast.Mult and isinstance(result, (list, tuple)):
        return ctx.built(result, 1)
    return result


def _binop_cost(op: type, a: Any, b: Any) -> int:
    if op is ast.Add and isinstance(a, (str, list, tuple)) and isinstance(b, (str, list, tuple)):
        return len(a) + len(b)  # the copy
    if op is ast.Mult:
        for seq, n in ((a, b), (b, a)):
            if isinstance(seq, (str, list, tuple)) and type(n) is int:
                size = len(seq) * max(n, 0)
                return 1 + size if size <= MAX_ITEMS else 1  # past the cap it is refused unbuilt
    return 1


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
        items: list = []
        weight = ctx.total(_collect(items, (_ev(e, ctx) for e in node.elts)))
        out: Any = items if isinstance(node, ast.List) else tuple(items)
        return ctx.built(out, weight)
    if isinstance(node, ast.Dict):
        pairs: list = []
        weight = ctx.total(_collect(pairs, (_ev(e, ctx) for kv in zip(node.keys, node.values) for e in kv)))
        ctx.charge(sum(ctx.cost(k) for k in pairs[::2]) or 1)  # each key is hashed
        out = dict(zip(pairs[::2], pairs[1::2]))
        return ctx.built(out, weight)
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
            ctx.charge(_compare_cost(ctx, type(op), left, right))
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
            if isinstance(target, (str, list, tuple)):
                n = len(range(*key.indices(len(target))))
                if n > MAX_ITEMS:
                    raise _fail(f"result would be longer than {MAX_ITEMS} items")  # before the copy
                ctx.charge(1 + n)
        else:
            key = _ev(sl, ctx)
            ctx.charge(ctx.cost(key) if isinstance(target, dict) else 1)  # a dict hashes the key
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
            ctx.charge(sum(ctx.cost(a) for a in args[:1]) or 1)
            return _size(target.get(*args))
        kwargs = {k.arg: _ev(k.value, ctx) for k in node.keywords}
        _wide(*args, *kwargs.values())
        if f.id == "round":
            digits = kwargs.get("ndigits", args[1] if len(args) > 1 else None)
            if isinstance(digits, int) and abs(digits) > MAX_ROUND_DIGITS:
                raise _fail(f"round digits must be between -{MAX_ROUND_DIGITS} and {MAX_ROUND_DIGITS}")
        ctx.charge(_call_cost(ctx, f.id, args, kwargs))
        result = _ALLOWED[f.id](*args, **kwargs)
        if any(result is arg for arg in args):
            return result  # an input handed back as it came (str(value)) is already in memory
        return _size(result)
    raise _fail(f"{type(node).__name__} is not allowed")


def eval_expr(expr: str, variables: dict) -> Any:
    try:
        return _ev(_parse(expr).body, _Ctx(variables))
    except NodeError:
        raise
    except Exception as e:  # runtime errors, RecursionError and MemoryError included
        raise _fail(str(e) or type(e).__name__) from e
