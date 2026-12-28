"""RFC 6962 style Merkle tree over ledger entry hashes, with standalone verifiers.

Nothing here touches a database: an SDK or an auditor can import this module and check
what a server says. Leaves and inner nodes are hashed with different prefixes, so an
inner node can never be passed off as an entry. All hashes are lowercase hex.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence

from src.core.exceptions import SignatureError
from src.core.models import InclusionProof, ProofStep, SignedTreeHead
from src.crypto.identity import canonical_json, sha256_hex, verify_payload

LEAF_PREFIX = b"\x00"
NODE_PREFIX = b"\x01"
EMPTY_ROOT = hashlib.sha256(b"").hexdigest()

# (level, index) -> hash of the full subtree over leaves [index * 2**level, (index+1) * 2**level)
NodeLookup = Callable[[int, int], str]


def leaf_hash(entry_hash: str) -> str:
    return hashlib.sha256(LEAF_PREFIX + bytes.fromhex(entry_hash)).hexdigest()


def node_hash(left: str, right: str) -> str:
    return hashlib.sha256(NODE_PREFIX + bytes.fromhex(left) + bytes.fromhex(right)).hexdigest()


def build_nodes(leaves: Sequence[str]) -> dict[tuple[int, int], str]:
    """Every full subtree over these leaf hashes. O(n)."""
    nodes: dict[tuple[int, int], str] = {}
    row, level = list(leaves), 0
    while row:
        nodes.update({(level, index): value for index, value in enumerate(row)})
        row = [node_hash(row[i], row[i + 1]) for i in range(0, len(row) - 1, 2)]
        level += 1
    return nodes


def _split(size: int) -> int:
    """The largest power of two smaller than `size` (size >= 2)."""
    return 1 << ((size - 1).bit_length() - 1)


def subtree_root(start: int, end: int, node: NodeLookup) -> str:
    """Root over leaves [start, end), for the ranges RFC 6962 recursion produces."""
    size = end - start
    if size == 0:
        return EMPTY_ROOT
    if size & (size - 1) == 0 and start % size == 0:
        level = size.bit_length() - 1
        return node(level, start >> level)
    middle = start + _split(size)
    return node_hash(subtree_root(start, middle, node), subtree_root(middle, end, node))


def root(leaves: Sequence[str]) -> str:
    nodes = build_nodes(leaves)
    return subtree_root(0, len(leaves), lambda level, index: nodes[level, index])


def inclusion_path(index: int, size: int, node: NodeLookup) -> list[ProofStep]:
    """Sibling hashes from leaf `index` up to the root of the first `size` leaves."""
    if not 0 <= index < size:
        raise ValueError(f"leaf {index} is not in a tree of size {size}")
    steps: list[ProofStep] = []
    start, end = 0, size
    while end - start > 1:
        middle = start + _split(end - start)
        if index < middle:
            steps.append(ProofStep(side="right", hash=subtree_root(middle, end, node)))
            end = middle
        else:
            steps.append(ProofStep(side="left", hash=subtree_root(start, middle, node)))
            start = middle
    return steps[::-1]


def consistency_path(first: int, second: int, node: NodeLookup) -> list[str]:
    """Proof that the tree of size `first` is a prefix of the tree of size `second`."""
    if not 0 < first <= second:
        raise ValueError(f"need 0 < first <= second, got {first} and {second}")
    path: list[str] = []
    start, end, whole = 0, second, True
    while first != end:
        middle = start + _split(end - start)
        if first <= middle:
            path.append(subtree_root(middle, end, node))
            end = middle
        else:
            path.append(subtree_root(start, middle, node))
            start, whole = middle, False
    if not whole:
        path.append(subtree_root(start, end, node))
    return path[::-1]


# --- Verifiers: no database, no trust in whoever produced the proof ----------


def verify_inclusion(
    leaf: str, index: int, size: int, path: Sequence[ProofStep], expected_root: str
) -> bool:
    """RFC 9162 2.1.3.2. The side of every sibling is derived, not taken on faith.

    `size` and `expected_root` must come from the same signed tree head: the path alone
    cannot tell apart sizes that give this leaf the same shape of tree.
    """
    if not 0 <= index < size:
        return False
    node, last, current = index, size - 1, leaf
    try:
        for step in path:
            if last == 0:
                return False
            if node & 1 or node == last:
                if step.side != "left":
                    return False
                current = node_hash(step.hash, current)
                while not node & 1 and node:
                    node, last = node >> 1, last >> 1
            else:
                if step.side != "right":
                    return False
                current = node_hash(current, step.hash)
            node, last = node >> 1, last >> 1
    except ValueError:  # not hex
        return False
    return last == 0 and current == expected_root


def verify_consistency(
    first: int, second: int, path: Sequence[str], first_root: str, second_root: str
) -> bool:
    """RFC 9162 2.1.4.2."""
    if not 0 < first <= second:
        return False
    if first == second:
        return not path and first_root == second_root
    steps = list(path)
    if first & (first - 1) == 0:  # an old tree that is a full subtree is left out of the proof
        steps.insert(0, first_root)
    if not steps:
        return False
    node, last = first - 1, second - 1
    while node & 1:
        node, last = node >> 1, last >> 1
    old = new = steps[0]
    try:
        for step in steps[1:]:
            if last == 0:
                return False
            if node & 1 or node == last:
                old, new = node_hash(step, old), node_hash(step, new)
                while not node & 1 and node:
                    node, last = node >> 1, last >> 1
            else:
                new = node_hash(new, step)
            node, last = node >> 1, last >> 1
    except ValueError:
        return False
    return last == 0 and old == first_root and new == second_root


def verify_tree_head(head: SignedTreeHead, network_public_key: str) -> bool:
    try:
        verify_payload(network_public_key, head.signing_payload(), head.signature)
    except (SignatureError, ValueError, TypeError):
        return False
    return True


def verify_proof(proof: InclusionProof, network_public_key: str) -> bool:
    """Check one entry end to end. Pass a key you already trust, not the one in the proof."""
    entry, head = proof.entry, proof.tree_head
    fields = entry.model_dump(mode="json", exclude={"entry_hash"})
    preimage = proof.preimage.encode()
    try:
        same_text = canonical_json(fields) == preimage
    except (ValueError, TypeError):
        return False
    return (
        same_text
        and sha256_hex(preimage) == entry.entry_hash
        and proof.leaf_hash == leaf_hash(entry.entry_hash)
        and verify_tree_head(head, network_public_key)
        and proof.tree_head_payload.encode() == canonical_json(head.signing_payload())
        and verify_inclusion(
            proof.leaf_hash, entry.seq - 1, head.tree_size, proof.path, head.root_hash
        )
    )
