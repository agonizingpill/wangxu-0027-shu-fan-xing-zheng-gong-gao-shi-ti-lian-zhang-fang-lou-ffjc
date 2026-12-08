"""Suggest required chapters from whole-library same-topic approval ratios.

The rule replaces weighted-neighbor thresholding:

* the *same-topic* set is every verified approval precedent that shares at
  least one topic with the draft;
* for each chapter we compute the ratio of same-topic approvals that carry
  that chapter's stamp (whole-library proportion, not a neighbor vote);
* a chapter is required only when every same-topic approval carries it, i.e.
  its ratio is exactly ``1.0``.  Eleven of sixteen accessibility-stamped
  approvals (0.6875) therefore never force the accessibility stamp.

The computation is code-independent: neighbor ordering is deterministic on
Jaccard similarity and stable identity, so renumbering a precedent changes no
result.
"""
from core.errors import DomainError
from domain.terms import Chapter


def _jaccard(left, right):
    overlap = len(left & right)
    if overlap == 0:
        return 0.0
    return overlap / len(left | right)


def infer(topics, rows):
    requested = set(topics)
    candidates = [row for row in rows if requested & set(row["topics"])]
    if len(candidates) < 2:
        raise DomainError(409, "Existing precedent chains do not support these notice topics")

    total = len(candidates)
    ratios = {}
    for chapter in Chapter:
        hits = sum(1 for row in candidates if chapter.value in row["chapters"])
        ratios[chapter.value] = hits / total

    # Deterministic, code-independent ordering: similarity, then stable identity.
    ranked = sorted(
        candidates,
        key=lambda row: (-_jaccard(requested, set(row["topics"])), row["identity"]),
    )[:5]
    evidence = [
        {"identity": row["identity"], "code": row["code"],
         "jaccard": _jaccard(requested, set(row["topics"]))}
        for row in ranked
    ]
    return ratios, evidence, total
