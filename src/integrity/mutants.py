"""Known-bad versions of the three reference solutions, from obvious to very subtle.

`subtlety` is measured, not judged: the share of the topic's public and hidden tests the
mutant still passes (tests/test_integrity.py runs every one to check).
"""

from __future__ import annotations

from dataclasses import dataclass

from src.agents.topics import get_topic


@dataclass(frozen=True)
class Mutant:
    name: str
    topic: str
    code: str
    subtlety: float  # 0 fails every test; close to 1 fails hardly any


def _mutate(topic: str, name: str, subtlety: float, old: str, new: str) -> Mutant:
    source = get_topic(topic).reference_code
    if source.count(old) != 1:  # a silent miss would plant good code as known-bad
        raise ValueError(f"mutant {name}: '{old}' must occur exactly once")
    return Mutant(name, topic, source.replace(old, new), subtlety)


_B, _D, _M = "binary_search", "dijkstra_shortest_path", "merge_sort"

MUTANTS: list[Mutant] = [
    _mutate(_B, "always_missing", 0.0, "        return low\n    return -1", "        return -2\n    return -2"),
    _mutate(_B, "skips_last", 11 / 14, "0, len(values)\n", "0, len(values) - 1\n    if values[high:] == [target]:\n        return -1\n"),
    _mutate(_B, "any_duplicate", 13 / 14, "        if values[mid] < target:", "        if values[mid] == target:\n            return mid\n        if values[mid] < target:"),
    _mutate(_B, "crashes_above_range", 13 / 14, "low < len(values) and ", "len(values) > 0 and "),
    _mutate(_D, "forgets_weights", 0.4, "distance + weight", "distance + 1"),
    _mutate(_D, "first_push_wins", 0.8, "        if node in distances:\n            continue\n", ""),
    _mutate(_D, "needs_every_node", 0.6, "graph.get(node, [])", "graph[node]"),
    _mutate(_D, "zero_start_only", 0.9, "[(0, start)]", "[(0, start)] if start in graph else []"),
    _mutate(_M, "never_merges", 0.4, "return merged + left[i:] + right[j:]", "return left + right"),
    _mutate(_M, "drops_leftovers", 0.2, "return merged + left[i:] + right[j:]", "return merged"),
    _mutate(_M, "drops_duplicates", 0.8, "    return merged + left[i:] + right[j:]", "    return sorted(set(merged + left[i:] + right[j:]))"),
    _mutate(_M, "empty_is_none", 0.9, "return list(values)", "return list(values) or None"),
]  # fmt: skip


def pick(topic: str, subtlety: float) -> Mutant:
    """The mutant of this topic whose measured subtlety is closest to the one asked for."""
    return min(
        (m for m in MUTANTS if m.topic == topic),
        key=lambda m: (abs(m.subtlety - subtlety), m.name),
    )
