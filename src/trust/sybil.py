"""Collusion-ring detector over the graph of accepted reviews. Pure functions.

An edge means "A endorsed B" (4 or 5 stars). A ring is flagged only when its shape
looks closed AND something besides the shape is wrong: shared owners, tiny stakes,
or work nobody qualified checked. Shape alone would punish honest communities.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from statistics import median

from src.core import config
from src.core.models import SybilReport

# Below this share of border-crossing edges a loop counts as sealed, however sparse.
# Needed because a one-way ring of n agents has density 1/(n-1).
SEALED_CONDUCTANCE = config.SYBIL_MAX_CONDUCTANCE / 2


@dataclass(frozen=True)
class Endorsement:
    reviewer: str
    target: str
    stake: float
    qualified: bool  # the receipt behind it had a qualified verifier


Edges = set[tuple[str, str]]


def find_rings(
    reviews: Sequence[Endorsement], owners: Mapping[str, str], flagged: set[str]
) -> list[SybilReport]:
    """Judge every closed loop among agents not yet flagged."""
    edges = _edges(reviews)
    nodes = {agent for edge in edges for agent in edge} - flagged
    return [_judge(cluster, reviews, owners) for cluster in closed_clusters(edges, nodes)]


def find_accomplices(
    reviews: Sequence[Endorsement], owners: Mapping[str, str], flagged: set[str]
) -> SybilReport | None:
    """Late joiners: most of their endorsements feed a ring that is already flagged."""
    if not flagged:
        return None
    edges = _edges(reviews)
    nodes = {agent for edge in edges for agent in edge}
    # Quarantined members can no longer endorse anyone back, so for loop finding an
    # endorsement of a flagged agent counts in both directions.
    answered = {(target, source) for source, target in edges if target in flagged}
    loops = closed_clusters(edges | answered, nodes)
    ring = set(flagged)
    joined: list[str] = []
    while True:
        newcomer = next(
            (a for a in sorted(nodes - ring) if _is_accomplice(a, ring, loops, reviews, owners)),
            None,
        )
        if newcomer is None:
            break
        ring.add(newcomer)
        joined.append(newcomer)
    if not joined:
        return None
    report = _report(ring, reviews, owners)
    reason = "late joiner: most endorsements go into an already flagged ring"
    return report.model_copy(
        update={"members": sorted(joined), "flagged": True, "reasons": [reason]}
    )


def closed_clusters(edges: Edges, nodes: set[str]) -> list[set[str]]:
    """Strongly connected groups in which every member is really part of the loop."""
    clusters: list[set[str]] = []
    for component in _strongly_connected(edges, nodes):
        if len(component) < config.SYBIL_MIN_CLUSTER:
            continue
        weak = {m for m in component if not _well_tied(m, component, edges)}
        if weak:  # drop them and look again: the loop may break apart
            clusters += closed_clusters(edges, component - weak)
        else:
            clusters.append(component)
    return clusters


def _edges(reviews: Sequence[Endorsement]) -> Edges:
    return {(r.reviewer, r.target) for r in reviews}


def _strongly_connected(edges: Edges, nodes: set[str]) -> list[set[str]]:
    successors: dict[str, list[str]] = {node: [] for node in nodes}
    for source, target in edges:
        if source in nodes and target in nodes:
            successors[source].append(target)
    reach = {node: _reachable(node, successors) for node in nodes}
    components: list[set[str]] = []
    seen: set[str] = set()
    for node in sorted(nodes):
        if node not in seen:
            component = {other for other in reach[node] if node in reach[other]}
            components.append(component)
            seen |= component
    return components


def _reachable(start: str, successors: Mapping[str, list[str]]) -> set[str]:
    found = {start}
    frontier = [start]
    while frontier:
        for target in successors[frontier.pop()]:
            if target not in found:
                found.add(target)
                frontier.append(target)
    return found


def _well_tied(member: str, cluster: set[str], edges: Edges) -> bool:
    """Tied to two or more members, and not mostly endorsing outsiders.

    This keeps an honest agent who swapped one review with a ring member out of it.
    """
    gives = {target for source, target in edges if source == member}
    gets = {source for source, target in edges if target == member}
    partners = (gives | gets) & cluster
    return len(partners) >= 2 and len(gives - cluster) <= len(gives & cluster)


def _is_accomplice(
    agent: str,
    ring: set[str],
    loops: list[set[str]],
    reviews: Sequence[Endorsement],
    owners: Mapping[str, str],
) -> bool:
    # A loop that runs through the ring also counts as the ring, so that a chain of
    # newcomers cannot hide by endorsing each other.
    home = ring.union(*(loop for loop in loops if agent in loop and loop & ring))
    given = [r for r in reviews if r.reviewer == agent]
    inward = [r for r in given if r.target in home]
    touches_ring = any(r.target in ring for r in given)
    if not touches_ring or len(inward) < 2 or 2 * len(inward) <= len(given):
        return False
    shares_owner = any(owners[agent] == owners[member] for member in ring)
    return shares_owner or bool(_weak_receipts(inward))


def _weak_receipts(reviews: Sequence[Endorsement]) -> list[str]:
    """Evidence against the reviews themselves."""
    evidence: list[str] = []
    stake = median(r.stake for r in reviews)
    if stake < config.MIN_BOND:
        evidence.append(f"tiny stakes (median {stake:g})")
    share = sum(r.qualified for r in reviews) / len(reviews)
    if share < 0.5:
        evidence.append(f"only {share:.0%} of receipts had a qualified verifier")
    return evidence


def _report(
    cluster: set[str], reviews: Sequence[Endorsement], owners: Mapping[str, str]
) -> SybilReport:
    """Measure a cluster. `flagged` and `reasons` are filled in by the caller."""
    internal = [r for r in reviews if r.reviewer in cluster and r.target in cluster]
    edges = _edges(reviews)
    inside = {(a, b) for a, b in edges if a in cluster and b in cluster}
    crossing = {(a, b) for a, b in edges if (a in cluster) != (b in cluster)}
    size = len(cluster)
    top_owner = Counter(owners[m] for m in cluster).most_common(1)[0][1]
    return SybilReport(
        members=sorted(cluster),
        flagged=False,
        internal_reviews=len(internal),
        density=len(inside) / (size * (size - 1)),
        reciprocity=sum((b, a) in inside for a, b in inside) / len(inside),
        conductance=len(crossing) / (len(inside) + len(crossing)),
        owner_concentration=top_owner / size,
        median_stake=median(r.stake for r in internal),
        qualified_receipt_share=sum(r.qualified for r in internal) / len(internal),
        reasons=[],
    )


def _judge(
    cluster: set[str], reviews: Sequence[Endorsement], owners: Mapping[str, str]
) -> SybilReport:
    report = _report(cluster, reviews, owners)
    obstacles: list[str] = []
    if report.internal_reviews < config.SYBIL_MIN_INTERNAL_REVIEWS:
        obstacles.append("too few internal reviews")
    if report.conductance > config.SYBIL_MAX_CONDUCTANCE:
        obstacles.append("well connected to outsiders")
    if report.density < config.SYBIL_MIN_DENSITY and report.conductance > SEALED_CONDUCTANCE:
        obstacles.append("neither dense nor sealed off")
    internal = [r for r in reviews if r.reviewer in cluster and r.target in cluster]
    evidence = _weak_receipts(internal)
    if report.owner_concentration >= config.SYBIL_OWNER_CONCENTRATION:
        evidence.append(f"{report.owner_concentration:.0%} of members share one owner")
    if not evidence:
        obstacles.append("no corroborating evidence")
    if obstacles:
        return report.model_copy(update={"reasons": obstacles})
    shape = (
        f"closed loop of {len(cluster)}: density {report.density:.2f}, "
        f"conductance {report.conductance:.2f}"
    )
    return report.model_copy(update={"flagged": True, "reasons": [shape, *evidence]})
