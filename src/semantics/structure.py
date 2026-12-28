"""Facts read from the reference code's syntax tree, and operation counts from running it."""

from __future__ import annotations

import ast
from dataclasses import dataclass

# Calls and syntax whose cost grows with the data but which loop counting cannot see.
_HIDDEN_COST = frozenset("sorted sum min max list set dict tuple index count insert remove "
                         "reverse sort extend copy join reversed any all".split())  # fmt: skip
COUNTER = "work_counter"


@dataclass(frozen=True)
class Facts:
    recursive: bool
    loops: int
    nested_loops: bool
    uses_heap: bool
    allocates: bool
    slices: bool
    hidden_cost: bool
    halving: bool

    @property
    def shape(self) -> str:
        """The growth of running time, only for the few shapes where it is certain."""
        if self.uses_heap and self.loops:
            return "heap"
        if self.recursive:
            return "n log n" if self.halving and self.slices and not self.nested_loops else ""
        if self.hidden_cost or self.slices or self.nested_loops:
            return ""
        if self.halving and self.loops == 1:
            return "log n"
        return ""


def read(code: str, function_name: str) -> Facts | None:
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        return None
    function = next(
        (n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == function_name), None
    )
    if function is None:
        return None
    nodes = list(ast.walk(tree))
    calls = [n for n in nodes if isinstance(n, ast.Call)]
    names = {c.func.id for c in calls if isinstance(c.func, ast.Name)}
    methods = {c.func.attr for c in calls if isinstance(c.func, ast.Attribute)}
    loops = [n for n in nodes if isinstance(n, (ast.For, ast.While, ast.comprehension))]
    nested = any(
        isinstance(inner, (ast.For, ast.While, ast.comprehension)) and inner is not loop
        for loop in loops
        for inner in ast.walk(loop)
    )
    slices = any(isinstance(n, ast.Slice) for n in nodes)
    membership = any(
        isinstance(n, ast.Compare) and isinstance(n.ops[0], (ast.In, ast.NotIn)) for n in nodes
    )
    halves = any(
        isinstance(n, ast.BinOp)
        and isinstance(n.op, (ast.FloorDiv, ast.RShift))
        and isinstance(n.right, ast.Constant)
        and n.right.value in (1, 2)
        for n in nodes
    )
    displays = (ast.List, ast.Dict, ast.Set, ast.ListComp, ast.DictComp, ast.SetComp)
    return Facts(
        recursive=any(
            isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == function_name
            for n in ast.walk(function)
        ),
        loops=len(loops),
        nested_loops=nested,
        uses_heap=bool(({"heappop", "heappush"} & (names | methods))),
        allocates=slices
        or any(isinstance(n, displays) for n in nodes)
        or bool({"list", "dict", "set", "sorted", "append"} & (names | methods)),
        slices=slices,
        hidden_cost=membership or bool(_HIDDEN_COST & (names | methods)),
        halving=halves,
    )


class _Counting(ast.NodeTransformer):
    """Add one to a global counter on every loop pass and function call."""

    def _bump(self, node: ast.For | ast.While | ast.FunctionDef) -> ast.AST:
        self.generic_visit(node)
        node.body = [*ast.parse(f"{COUNTER} += 1").body, *node.body]
        if isinstance(node, ast.FunctionDef):  # `global` must precede every use
            node.body = [ast.Global(names=[COUNTER]), *node.body]
        return node

    visit_For = visit_While = visit_FunctionDef = _bump


def counting_code(code: str, function_name: str) -> str:
    """The code plus `counted_run(*args)`, which returns how many steps one call took."""
    tree = _Counting().visit(ast.parse(code))
    wrapper = (
        f"{COUNTER} = 0\n"
        "def counted_run(*args):\n"
        f"    global {COUNTER}\n"
        f"    {COUNTER} = 0\n"
        f"    {function_name}(*args)\n"
        f"    return {COUNTER}\n"
    )
    tree.body += ast.parse(wrapper).body
    return ast.unparse(ast.fix_missing_locations(tree))
