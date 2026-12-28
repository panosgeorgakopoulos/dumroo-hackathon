"""The lesson library: three topics, each with a lesson, a reference and two test sets.

Public tests are what the author sees. Hidden tests go to the auditor only and cover
the edge cases. Every function must also leave its arguments unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from src.core.models import TestCase


class UnknownTopicError(ValueError):
    pass


@dataclass(frozen=True)
class Topic:
    title: str
    learning_objectives: list[str]
    function_name: str
    signature_spec: str
    edge_case_requirements: list[str]
    public_tests: list[TestCase]
    hidden_tests: list[TestCase]
    lesson_markdown: str
    reference_code: str
    exercises: list[str]


def _case(name: str, expected: Any, *args: Any) -> TestCase:
    return TestCase(name=name, args=list(args), expected=expected)


NO_MUTATION = "Do not modify the arguments you are given."

# --- Binary search -------------------------------------------------------------

_SEARCH_VALUES = [1, 3, 5, 7, 9, 11, 13]

BINARY_SEARCH = Topic(
    title="Binary search: finding a value by halving",
    learning_objectives=[
        "Explain why sorted input lets each comparison discard half of the candidates.",
        "Write a loop with a clear invariant and no off-by-one errors.",
        "Return the first position when a value appears more than once.",
    ],
    function_name="binary_search",
    signature_spec="binary_search(values: list[int], target: int) -> int",
    edge_case_requirements=[
        "Return -1 when the target is absent, including for an empty list.",
        "Find the target in the first and the last position.",
        "With duplicates, return the index of the first occurrence.",
        NO_MUTATION,
    ],
    public_tests=[
        _case("target_in_the_middle", 3, _SEARCH_VALUES, 7),
        _case("target_in_left_half", 1, _SEARCH_VALUES, 3),
        _case("target_in_right_half", 5, _SEARCH_VALUES, 11),
        _case("absent_between_values", -1, _SEARCH_VALUES, 4),
        _case("absent_below_range", -1, _SEARCH_VALUES, 0),
    ],
    hidden_tests=[
        _case("target_is_last_element", 6, _SEARCH_VALUES, 13),
        _case("target_is_first_element", 0, _SEARCH_VALUES, 1),
        _case("empty_list", -1, [], 5),
        _case("single_element_present", 0, [42], 42),
        _case("single_element_absent", -1, [42], 7),
        _case("two_elements_last", 1, [2, 4], 4),
        _case("duplicates_return_first", 1, [1, 2, 2, 2, 3], 2),
        _case("absent_above_range", -1, _SEARCH_VALUES, 99),
        _case("negative_values", 1, [-9, -4, 0, 6], -4),
    ],
    lesson_markdown="""\
# Binary search

## The idea
You are looking for a word in a paper dictionary. You do not read from page one:
you open the middle, see whether your word comes earlier or later, and throw away
the other half. Binary search does the same with a **sorted** list.

## The invariant
Keep a half-open window `[low, high)` with this promise: *if the target is in the
list, its first occurrence is at `low` or later, and no later than `high`.*

- Look at `mid = (low + high) // 2`.
- If `values[mid] < target`, everything up to `mid` is too small: `low = mid + 1`.
- Otherwise `mid` might be the answer: `high = mid`.

When `low == high` the window is empty and `low` is the only place left to check.

## Worked example
Find `11` in `[1, 3, 5, 7, 9, 11, 13]`.

| low | high | mid | values[mid] | decision |
|-----|------|-----|-------------|----------|
| 0 | 7 | 3 | 7 | too small, `low = 4` |
| 4 | 7 | 5 | 11 | not smaller, `high = 5` |
| 4 | 5 | 4 | 9 | too small, `low = 5` |

`low == high == 5` and `values[5] == 11`, so the answer is **5**.

## Complexity
Each step halves the window, so it takes **O(log n)** time and **O(1)** memory.
A million items need about 20 comparisons.

## Common mistakes
- Starting with `high = len(values) - 1` but keeping the half-open loop, which
  never examines the last element.
- Writing `low = mid` instead of `mid + 1`, which loops forever.
- Returning as soon as a match is seen, which may not be the first duplicate.
- Indexing `values[low]` without checking `low < len(values)` (empty list).
- Using it on unsorted data.
""",
    reference_code='''\
def binary_search(values: list[int], target: int) -> int:
    """Index of the first occurrence of target in sorted values, or -1."""
    low, high = 0, len(values)
    while low < high:
        mid = (low + high) // 2
        if values[mid] < target:
            low = mid + 1
        else:
            high = mid
    if low < len(values) and values[low] == target:
        return low
    return -1
''',
    exercises=[
        "Trace `binary_search([2, 4, 6, 8], 8)` by hand, listing low, high and mid each step.",
        "Change the function to return the position where a missing target should be inserted.",
        "Use two binary searches to count how often a value occurs in a sorted list.",
    ],
)

# --- Dijkstra ------------------------------------------------------------------

_ROADS = {
    "A": [["B", 4], ["C", 1]],
    "B": [["D", 1]],
    "C": [["B", 2], ["D", 5]],
    "D": [],
}

DIJKSTRA = Topic(
    title="Dijkstra's algorithm: cheapest routes in a weighted graph",
    learning_objectives=[
        "Model a map as a graph with non-negative edge weights.",
        "Use a priority queue to settle the closest unsettled node first.",
        "Explain why unreachable nodes never receive a distance.",
    ],
    function_name="dijkstra_shortest_path",
    signature_spec=(
        "dijkstra_shortest_path(graph: dict[str, list[list]], start: str) -> dict[str, int]"
    ),
    edge_case_requirements=[
        "graph maps a node to [neighbour, non-negative weight] pairs.",
        "Return the distance from start to every reachable node, including start.",
        "Leave unreachable nodes out of the result.",
        "A neighbour may have no entry of its own in the graph.",
        NO_MUTATION,
    ],
    public_tests=[
        _case("small_road_map", {"A": 0, "B": 3, "C": 1, "D": 4}, _ROADS, "A"),
        _case("single_edge", {"A": 0, "B": 7}, {"A": [["B", 7]], "B": []}, "A"),
        _case("straight_line", {"X": 0, "Y": 2, "Z": 5}, {"X": [["Y", 2]], "Y": [["Z", 3]]}, "X"),
    ],
    hidden_tests=[
        _case("unreachable_node_omitted", {"A": 0, "B": 1}, {"A": [["B", 1]], "C": []}, "A"),
        _case("single_node", {"A": 0}, {"A": []}, "A"),
        _case("start_without_entry", {"Q": 0}, {}, "Q"),
        _case("neighbour_without_entry", {"A": 0, "B": 2}, {"A": [["B", 2]]}, "A"),
        _case("start_in_the_middle", {"B": 0, "D": 1}, _ROADS, "B"),
        _case(
            "cycle_and_duplicate_edges",
            {"A": 0, "B": 2, "C": 3},
            {"A": [["B", 9], ["B", 2]], "B": [["C", 1]], "C": [["A", 1]]},
            "A",
        ),
        _case(
            "zero_weight_edges",
            {"A": 0, "B": 0, "C": 0},
            {"A": [["B", 0]], "B": [["C", 0]], "C": [["A", 0]]},
            "A",
        ),
    ],
    lesson_markdown="""\
# Dijkstra's shortest paths

## The idea
You want the cheapest way from your home to every place in town. Explore outward
in order of distance: the closest place you have not finished yet can never be
reached more cheaply by going somewhere farther first, **as long as no road has a
negative length**.

## The algorithm
1. Put `(0, start)` in a priority queue.
2. Pop the entry with the smallest distance.
3. If that node is already settled, skip it. Otherwise record its distance.
4. For each neighbour that is not settled, push `(distance + weight, neighbour)`.
5. Repeat until the queue is empty.

## Worked example
Roads: `A->B 4`, `A->C 1`, `C->B 2`, `B->D 1`, `C->D 5`, starting at `A`.

| popped | settled so far | pushed |
|--------|----------------|--------|
| (0, A) | A=0 | (4, B), (1, C) |
| (1, C) | C=1 | (3, B), (6, D) |
| (3, B) | B=3 | (4, D) |
| (4, D) | D=4 | |

The leftovers `(4, B)` and `(6, D)` are skipped. Going through `C` made `B` cheaper
than the direct road.

## Complexity
With a binary heap: **O((V + E) log E)** time and **O(V + E)** memory.

## Common mistakes
- Settling a node when it is pushed instead of when it is popped.
- Assuming every neighbour has its own entry in the graph.
- Reporting unreachable nodes with a fake distance such as 0.
- Using it with negative weights (use Bellman-Ford instead).
""",
    reference_code='''\
import heapq


def dijkstra_shortest_path(graph: dict, start: str) -> dict:
    """Cheapest distance from start to every node that can be reached."""
    distances: dict = {}
    queue = [(0, start)]
    while queue:
        distance, node = heapq.heappop(queue)
        if node in distances:
            continue
        distances[node] = distance
        for neighbour, weight in graph.get(node, []):
            if neighbour not in distances:
                heapq.heappush(queue, (distance + weight, neighbour))
    return distances
''',
    exercises=[
        "Run the algorithm on paper from node C of the worked example and list each pop.",
        "Extend it to return the actual route to a destination, not only its length.",
        "Find a three-node graph with one negative edge where Dijkstra gives a wrong answer.",
    ],
)

# --- Merge sort ----------------------------------------------------------------

MERGE_SORT = Topic(
    title="Merge sort: divide, sort, combine",
    learning_objectives=[
        "Break a problem into two smaller copies of itself and name the base case.",
        "Merge two sorted lists in linear time.",
        "Explain why the running time is n log n in every case.",
    ],
    function_name="merge_sort",
    signature_spec="merge_sort(values: list[int]) -> list[int]",
    edge_case_requirements=[
        "Return a new list in ascending order.",
        "Handle empty and one-element lists.",
        "Keep every duplicate.",
        NO_MUTATION,
    ],
    public_tests=[
        _case("mixed_order", [1, 2, 4, 5, 8], [5, 2, 8, 1, 4]),
        _case("already_sorted", [1, 2, 3], [1, 2, 3]),
        _case("reversed_order", [1, 2, 3, 4], [4, 3, 2, 1]),
    ],
    hidden_tests=[
        _case("empty_list", [], []),
        _case("single_element", [7], [7]),
        _case("two_elements", [1, 9], [9, 1]),
        _case("duplicates_kept", [1, 2, 2, 3, 3, 3], [3, 2, 3, 1, 3, 2]),
        _case("all_equal", [4, 4, 4], [4, 4, 4]),
        _case("negative_values", [-5, -1, 0, 3], [0, -1, 3, -5]),
        _case("odd_length_largest_first", [1, 2, 3, 4, 100], [100, 3, 1, 4, 2]),
    ],
    lesson_markdown="""\
# Merge sort

## The idea
Sorting a big pile of exam papers is hard. Merging two piles that are **already
sorted** is easy: keep taking whichever top paper comes first. So split the pile
in half, sort each half the same way, and merge.

## The algorithm
1. A list with zero or one element is already sorted (the base case).
2. Split the list into a left and a right half.
3. Sort each half with merge sort.
4. Merge: compare the two front items, take the smaller, repeat. Then append
   whatever is left over.

## Worked example
`[5, 2, 8, 1]`
- split into `[5, 2]` and `[8, 1]`
- sort them into `[2, 5]` and `[1, 8]`
- merge: 1 (right), 2 (left), 5 (left), then the leftover 8

Result: `[1, 2, 5, 8]`.

## Complexity
There are about `log n` levels of splitting and each level merges `n` items:
**O(n log n)** time in the best, average and worst case, with **O(n)** extra memory.

## Common mistakes
- Forgetting to append the leftovers after one side runs out.
- Using `len(values) == 1` as the only base case, so an empty list recurses forever.
- Taking from the right side on ties, which breaks stability.
- Sorting the caller's list in place when a new list was promised.
""",
    reference_code='''\
def merge_sort(values: list[int]) -> list[int]:
    """A new list with the same items in ascending order."""
    if len(values) <= 1:
        return list(values)
    middle = len(values) // 2
    left, right = merge_sort(values[:middle]), merge_sort(values[middle:])
    merged: list[int] = []
    i = j = 0
    while i < len(left) and j < len(right):
        if left[i] <= right[j]:
            merged.append(left[i])
            i += 1
        else:
            merged.append(right[j])
            j += 1
    return merged + left[i:] + right[j:]
''',
    exercises=[
        "Draw the tree of splits and merges for [6, 3, 9, 1, 7].",
        "Change the merge so that it also removes duplicates.",
        "Count the inversions in a list by extending the merge step.",
    ],
)

TOPICS: dict[str, Topic] = {
    "binary_search": BINARY_SEARCH,
    "dijkstra_shortest_path": DIJKSTRA,
    "merge_sort": MERGE_SORT,
}


def get_topic(name: str) -> Topic:
    if name not in TOPICS:
        raise UnknownTopicError(f"unknown topic '{name}'; valid topics: {', '.join(TOPICS)}")
    return TOPICS[name]
