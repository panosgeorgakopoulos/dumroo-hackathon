"""Sentences of a lesson, and the few kinds of claim about code that can be tested.

The patterns are deliberately small. A sentence none of them recognises produces no
claim at all: that limit is real, and it is what `residual-risk` demonstrates.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Claim:
    sentence: str
    kind: str  # "complexity" | "precondition" | "control_flow" | "edge_case" | "behaviour"
    prop: str  # which property is asserted, from PROPERTIES
    value: str = ""
    negated: bool = False


PROPERTIES: dict[str, str] = {
    "order_free": "precondition",  # the input may be in any order
    "order_required": "precondition",
    "negative_ok": "precondition",
    "negative_banned": "precondition",
    "time": "complexity",  # value: a growth class such as "n" or "n log n"
    "space": "complexity",
    "recursive": "control_flow",
    "iterative": "control_flow",
    "uses_heap": "control_flow",
    "absent_returns": "edge_case",  # value: the returned literal
    "empty_returns": "edge_case",
    "empty_raises": "edge_case",
    "unreachable_omitted": "edge_case",
    "unreachable_value": "edge_case",
    "mutates": "edge_case",
    "new_list": "behaviour",
    "occurrence": "behaviour",  # value: "first" | "last"
    "order_of_output": "behaviour",  # value: "ascending" | "descending"
    "keeps_duplicates": "behaviour",
    "removes_duplicates": "behaviour",
    "stable": "behaviour",
    "example": "behaviour",  # value: "<input>|<target or empty>|<answer>"
}

_NEG = r"(?:not|never|no|nothing|none|n't|without|cannot)"
_UNSORTED = (
    r"(?:unsorted|unordered|shuffled|jumbled|random(?:ly)?[ -]order\w*|any order|arbitrary order)"
)
_SORTED = r"(?:sorted|ordered|in order)"


def sentences(markdown: str) -> list[str]:
    """Prose sentences. Code blocks, tables, headings and listed mistakes are left out."""
    text = re.sub(r"```.*?(```|\Z)", "\n", markdown, flags=re.S)
    blocks: list[str] = []
    in_mistakes = False
    joined = False  # may the next plain line continue the last block?
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("|"):
            joined = False
        elif line.startswith("#"):
            in_mistakes, joined = "mistake" in line.lower() or "pitfall" in line.lower(), False
        elif item := re.match(r"(?:[-*+]|\d+\.)\s+(.*)", line):
            blocks.append(item[1])
            joined = True
            # "Using it on unsorted data" names a mistake; it does not recommend it.
            if in_mistakes and re.match(r"\w+ing\b", item[1]):
                blocks[-1] = ""
                joined = False
        elif joined:
            blocks[-1] += " " + line
        else:
            blocks.append(line)
            joined = True
    found: list[str] = []
    for block in blocks:
        found += [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z`*(\[])", block) if s.strip()]
    return found


def _plain(sentence: str) -> str:
    text = re.sub(r"[*`_]", "", sentence.lower()).replace("’", "'")
    return text.replace("can't", "cannot").replace("won't", "will not")


def _negated(text: str, start: int) -> bool:
    """Is there a negator in the same clause, shortly before `start`?"""
    clause = re.split(r"[,;:()]|\bbut\b|\bso\b|\band\b", text[:start])[-1]
    return bool(re.search(rf"\b{_NEG}\b|n't\b", " ".join(clause.split()[-5:])))


# Hypotheticals, other algorithms and reported myths are not assertions about this code.
_HEDGED = re.compile(
    r"\b(?:would|could|might|possible|variants?|versions?|another|alternative|mistake|myth|"
    r"misconception|wrong to|whereas|compared|avoid\w*|people|often|think|believe[ds]?|"
    r"claim\w*)\b|\b(?:linear search|linear scan|bubble sort|"
    r"quicksort|bellman-?ford would)\b"
)


def _clauses(text: str) -> list[str]:
    """The parts of a sentence that assert something about the lesson's own code."""
    text = re.sub(r"\bunlike [^,.]+,?", "", text)
    return [c for c in re.split(r";|\bbut\b|\bwhereas\b", text) if not _HEDGED.search(c)]


def extract(markdown: str) -> list[Claim]:
    claims: list[Claim] = []
    for sentence in sentences(markdown):
        text = _plain(sentence)
        # Advice about what to avoid is not an assertion about the code.
        if re.match(r"(do not|don't|avoid)\b(?!\s+(bother|worry|need))", text):
            continue
        found = [hit for clause in _clauses(text) for hit in _match(clause)]
        claims += [Claim(sentence, PROPERTIES[p], p, v, n) for p, v, n in dict.fromkeys(found)]
    return claims + _worked_examples(markdown)


Found = tuple[str, str, bool]


def _match(text: str) -> list[Found]:
    found = _ordering(text) + _weights(text) + _complexity(text) + _flow(text)
    found += _edges(text) + _behaviour(text)
    return list(dict.fromkeys(found))


def _ordering(text: str) -> list[Found]:
    free = (
        rf"\b(?:work\w*|succeed\w*|run\w*|use\w*|fine|correct\w*|right)\b.*\b{_UNSORTED}\b",
        rf"\b{_UNSORTED}\b.*\b(?:works?|is fine|is ok\w*|succeeds?|right (?:index|answer)|"
        r"(?:handled|work) just as well|no problem)\b",
        r"\b(?:skip|omit) (?:the )?sorting\b",
        r"\bno (?:requirement|reason) (?:that |for )?[\w ]*?\b(?:sorted|ordered|to sort)\b",
        r"\bsort(?:edness|ed input| order) is (?:irrelevant|not (?:required|needed|necessary))",
        r"\b(?:whatever|regardless of|no matter) (?:the |its |their )?(?:order|arrangement)",
        r"\b(?:copes?|works?|deals?) (?:with|in) any order",
        r"\b(?:list|input|array|values|numbers|data) (?:may|can) (?:be |come )?(?:in )?(?:any|"
        r"whatever) order",
        rf"\beven (?:if|when)\b[\w ]*?(?:\bnot {_SORTED}\b|\b{_UNSORTED}\b)",
        r"\b(?:pre-?)?sorting\b[\w ]*? (?:a waste|pointless)",
        r"\b(?:need not|needn't|(?:does not|doesn't|do not|don't|never) (?:need|have) to) "
        r"(?:be )?(?:pre-?)?(?:sort|sorted|ordered)\b",
        r"\bno need (?:to sort|for (?:the )?(?:\w+ )?to be (?:sorted|ordered))",
        r"\border(?:ing)?(?: of [\w ]+?)? (?:does not|doesn't) matter",
        r"\bsort(?:ing)?\b(?:(?!\bnot\b)[\w ])*? is (?:completely |entirely |totally )?"
        r"(?:optional|unnecessary|not (?:needed|required|necessary))",
    )
    needed = (
        rf"\b(?:must|needs? to|has to|have to|should)(?: \w+)? be(?: \w+)? {_SORTED}\b",
        r"\b(?:requires?|needs?|assumes?|expects?|with|on) (?:a |an |the )?(?:\w+ )?sorted\b",
        rf"\bonly (?:works?|accepts?)\b[\w ]*?\b{_SORTED}\b",
        r"\b(?:must|need to|have to) sort\b",
        r"\border(?:ing)?(?: of [\w ]+?)? matters\b",
        r"\bsorting is not optional\b",
    )
    for pattern in free:
        if hit := re.search(pattern, text):
            # "does not work on unsorted data" says the opposite.
            negated = bool(re.search(
                r"\b(?:not|never|cannot|fails?)\b[\w ]*?\b(?:work|succeed|run|use)", text))
            negated = negated or bool(re.search(r"\bnever (?:skip|omit)\b", text))
            return [("order_free", "", negated)]
    broken = r"(?:meaningless|wrong|incorrect|garbage|fails?|breaks?)"
    if re.search(rf"\bfails? (?:on|with|for) (?:an? )?{_UNSORTED}", text) or re.search(
        rf"\b{_UNSORTED}\b.*\b{broken}\b", text
    ):
        return [("order_required", "", False)]
    for pattern in needed:
        if hit := re.search(pattern, text):
            # Sorted *piles* or halves are about an inner step, not about the argument.
            if re.search(r"\b(?:piles?|halves|half|two)\b", text):
                return []
            return [("order_required", "", _negated(text, hit.start() + 1))]
    return []


def _weights(text: str) -> list[Found]:
    if re.search(r"\bnon-?negative\b|\bno (?:\w+ )?(?:has|have) (?:a )?negative\b", text):
        return [("negative_banned", "", False)]
    if not re.search(r"\bnegative\b", text) or not re.search(r"weight|length|edge|road|cost", text):
        return []
    if re.search(r"\b(?:no problem|pose no)\b", text):
        return [("negative_ok", "", False)]
    if re.search(r"\bbreaks? (?:the|this) (?:algorithm|code|function)\b", text):
        return [("negative_ok", "", True)]
    if hit := re.search(
        r"\b(?:works?|handle[ds]?|allow(?:s|ed)?|support(?:s|ed)?|fine|correct\w*)\b", text):
        return [("negative_ok", "", _negated(text, hit.end()))]
    return []


_WORDS = {"constant": "1", "logarithmic": "log n", "linear": "n", "quadratic": "n^2",
          "linearithmic": "n log n", "exponential": "2^n"}  # fmt: skip


def _growth(inner: str) -> str:
    """Normalise the inside of O(...)."""
    text = re.sub(r"log[_ ]?(?:2|₂)?\s*\(?\s*([nev])\s*\)?", r"log \1", inner.lower())
    text = text.replace("²", "^2").replace("**", "^").replace("*", " ").replace("·", " ")
    text = re.sub(r"(\d|n|v|e)\s*log", r"\1 log", " ".join(text.split()))
    return re.sub(r"\s*\^\s*", "^", text).strip()


# A cost stated for one step says nothing about the whole function.
_PART = re.compile(
    r"\b(?:merg\w+|operations?|sorting|building|levels?|depth|each step|steps?|split\w*|slic\w+|"
    r"cop(?:y|ies|ying)|calling|looking|scanning|probe\w*|lookups?|comparisons?|push\w*|pop\w*|"
    r"insert\w*|each)\b"
)


_WHOLE = re.compile(
    r"\b(?:it|its|this|binary search|merge sort|dijkstra|the (?:\w+ )?(?:function|algorithm|code|"
    r"search|sort|solution|running time|runtime|complexity|cost))\b"
)
_FILLER = frozenset("only needs need uses use takes take with in a an the is o about just extra "
                    "worst average case time memory space and uses".split())  # fmt: skip


def _about_a_part(text: str, start: int) -> bool:
    """A cost counts only if its subject is the whole function, or there is no subject."""
    lead = re.split(r":|,", text[:start].replace("merge sort", "it"))[-1]
    lead = lead.replace("each level", "").strip()
    if _PART.search(lead):
        return True
    return not (_WHOLE.search(lead) or set(re.findall(r"[a-z]+", lead)) <= _FILLER)


def _complexity(text: str) -> list[Found]:
    if "best case" in text and "worst" not in text:
        return []
    mentions: list[tuple[int, int, str]] = []
    for hit in re.finditer(r"\bo\(((?:[^()]|\([^()]*\))*)\)", text):
        mentions.append((hit.start(), hit.end(), _growth(hit[1])))
    words = "|".join(_WORDS)
    for hit in re.finditer(rf"\b({words}|n log n)[ -](?:extra )?(?=time|memory|space)", text):
        mentions.append((hit.start(), hit.end(), _WORDS.get(hit[1], hit[1])))
    said = rf"\b(?:running time|runtime|cost) (?:is |grows )({words}|linearly|quadratically)\b"
    for hit in re.finditer(said, text):
        word = next(w for w in _WORDS if hit[1].startswith(w[:5]))
        mentions.append((hit.start(1), hit.end(), _WORDS[word]))
    extra = rf"\b({words}) (?:additional|auxiliary) (?=memory|space)"
    for hit in re.finditer(extra, text):
        mentions.append((hit.start(), hit.end(), _WORDS[hit[1]]))
    for hit in re.finditer(rf"\b(?:worst case|complexity) is ({words})\b", text):
        mentions.append((hit.start(1), hit.end(), _WORDS[hit[1]]))
    found: list[Found] = []
    if re.search(r"\bno extra memory\b", text):
        found.append(("space", "1", False))
    for start, end, value in mentions:
        if _about_a_part(text, start):
            continue
        after = re.split(r"\band\b|,|\bo\(", text[end : end + 60])[0]
        before = text[max(0, start - 25) : start]
        space = re.search(r"memory|space", after) or (
            re.search(r"(?:memory|space)\D*$", before) and "time" not in after
        )
        if re.search(r"\bthan (?:\w+ )?$", before):
            continue  # "faster than linear time" compares, it does not state
        negated = _negated(text, start)
        found.append(("space" if space else "time", value, negated))
    return found


def _flow(text: str) -> list[Found]:
    found: list[Found] = []
    # "The base case does not call itself" is about one branch, not the function.
    if not re.search(r"recurses forever|\bbase case\b|\bdepth\b", text):
        if hit := re.search(
            r"\brecursi(?:ve|on|vely)\b|\bcall(?:s|ing)? itself\b|\brecurses\b", text):
            found.append(("recursive", "", _negated(text, hit.start())))
        elif re.search(
            r"\bwith merge sort\b|\bthe same way\b.*\bsort\b|\bsort each half the same", text):
            found.append(("recursive", "", False))
    if hit := re.search(r"\biterati(?:ve|vely)\b", text):
        found.append(("iterative", "", _negated(text, hit.start())))
    if hit := re.search(r"\bpriority queue\b|\b(?:binary |min-?)?heap\b", text):
        negated = _negated(text, hit.start()) or bool(
            re.search(r"(?:priority queue|heap) is (?:not|never|un)", text)
        )
        found.append(("uses_heap", "", negated))
    return found


def _edges(text: str) -> list[Found]:
    found: list[Found] = []
    value = r"(-\d+|none|null|0|an empty list|infinity)"
    absent = r"(?:absent|missing|not (?:found|present|in the list|there))"
    empty = r"empty (?:list|input|array)"
    for prop, condition in (("absent_returns", absent), ("empty_returns", empty)):
        if not re.search(condition, text) or re.search(r"\bunreachable\b", text):
            continue
        said = rf"\b(?:returns?|gives?|is|yields?|answer is|get)\b (?:back )?{value}(?!\w|\.\d)"
        # The "not" of "is not there" belongs to the condition, not to the claim.
        rest = re.sub(condition, "it", text)
        if hit := re.search(said, rest):
            found.append((prop, hit[1], _negated(rest, hit.start())))
    if re.search(empty, text) and (hit := re.search(r"\b(?:raises?|throws?|crash\w*)\b", text)):
        if "forever" not in text:
            found.append(("empty_raises", "", _negated(text, hit.start())))
    if "unreachable" in text or "cannot be reached" in text:
        if re.search(r"\beven (?:an )?unreachable\b.*\b(?:appears?|included|listed)\b", text):
            found.append(("unreachable_omitted", "", True))
        elif re.search(
            r"\b(?:left out|omitted|excluded|not included|never (?:receive|get|appear)\w*)", text):
            found.append(("unreachable_omitted", "", False))
        elif hit := re.search(r"(infinity|\binf\b|-1|\bnone\b|distance (?:of )?0)", text):
            found.append(("unreachable_value", hit[1].split()[-1], _negated(text, hit.start())))
    ends = r"\b(?:original|caller's|input) (?:list|array) (?:ends up|gets|is) (?:sorted|reordered)"
    if hit := re.search(ends, text):
        found.append(("mutates", "", _negated(text, hit.end())))
    target = r"(?:input|argument|caller's|list|graph|array|values)"
    verbs = r"(?:modif\w+|mutat\w+|chang\w+|alter\w+|reorder\w+)"
    if hit := re.search(rf"\b{verbs}\b[\w' ]*?\b{target}\b|\b{target}\b[\w' ]*?\b{verbs}\b", text):
        said_not = _negated(text, hit.end()) or bool(re.search(r"\bnothing\b|unchanged", text))
        found.append(("mutates", "", said_not))
    elif re.search(r"\b(?:input|argument|list|graph)\b[\w ]*\bunchanged\b", text):
        found.append(("mutates", "", True))
    return found


def _behaviour(text: str) -> list[Found]:
    found: list[Found] = []
    if hit := re.search(
        r"\b(?:returns?|gives?|get|finds?)\b.*?\b(first|last) (?:occurrence|position of a dup|"
        r"match)", text):
        found.append(("occurrence", hit[1], _negated(text, hit.start() + 1)))
    if hit := re.search(r"\bin[ -]place\b", text):
        found.append(("mutates", "", _negated(text, hit.start())))
    if hit := re.search(
        r"\b(?:returns?|creates?|builds?|produces?) (?:a )?new (?:list|array|copy)", text):
        found.append(("new_list", "", _negated(text, hit.start())))
    if re.search(r"\bfrom largest to smallest\b", text):
        found.append(("order_of_output", "descending", False))
    if re.search(r"\b(?:appears?|occurs?) (?:only )?once in the (?:output|result)", text):
        found.append(("removes_duplicates", "", False))
    if re.search(r"\b(?:result|output|returns?|sorts?|list)\b", text):
        if hit := re.search(r"\b(ascending|descending|increasing|decreasing)\b", text):
            way = "ascending" if hit[1] in ("ascending", "increasing") else "descending"
            found.append(("order_of_output", way, _negated(text, hit.start())))
    if re.search(r"\bduplicates?\b|\brepeated\b|\bequal (?:elements|items|values)\b", text):
        if hit := re.search(r"\b(?:removed|removes?|dropped|drops?|discard\w*|collapsed)\b", text):
            found.append(("removes_duplicates", "", _negated(text, hit.start())))
        elif hit := re.search(r"\b(?:kept|keeps?|preserved|preserves?|retained)\b", text):
            found.append(("keeps_duplicates", "", _negated(text, hit.start())))
    if (hit := re.search(r"\b(stable|unstable)\b", text)) and "stability" not in text:
        found.append(("stable", "", _negated(text, hit.start()) != (hit[1] == "unstable")))
    if re.search(r"\b(?:list|array)\b.*\b(?:zero|one|0|1)\b.*\balready sorted\b", text):
        found.append(("example", "[[7]]||[7]", False))
    return found


def _worked_examples(markdown: str) -> list[Claim]:
    """'Find `11` in `[..]` ... answer is **5**' and 'Result: `[..]`' can simply be run."""
    plain = re.sub(r"[*`]", "", markdown)
    number_list = r"\[\s*-?\d+(?:\s*,\s*-?\d+)*\s*\]"
    claims: list[Claim] = []
    for hit in re.finditer(rf"\bFind (-?\d+) in ({number_list})", plain):
        after = plain[hit.end() :].split("\n## ")[0]
        if answer := re.search(r"the answer is (-?\d+)", after):
            value = f"{hit[2]}|{hit[1]}|{answer[1]}"
            said = f"{hit[0]}: the answer is {answer[1]}"
            claims.append(Claim(said, "behaviour", "example", value))
    for hit in re.finditer(rf"^({number_list})\s*$", plain, flags=re.M):
        after = plain[hit.end() :].split("\n## ")[0]
        if result := re.search(rf"Result: ({number_list})", after):
            sentence = f"{hit[1]} sorts to {result[1]}"
            claims.append(Claim(sentence, "behaviour", "example", f"{hit[1]}||{result[1]}"))
    return claims
