# SPDX-License-Identifier: Apache-2.0
"""Match headers to dictionary roles, with a confidence band.

Input is the header text and the column's inferred type. No cell is read. A score is a
rank, not a probability. Nothing here confirms a role: `role` stays empty until a
person confirms, and only the `high` band is meant for use by checks.
"""

from dataclasses import dataclass

from prepgate_engine.roles.normalise import normalise_header, raw_tokens, tokens_of
from prepgate_engine.settings import BANDS, Dictionary, ParsingSettings, Role

LEAKAGE_BY_ROLE = "role"
LEAKAGE_BY_OUTCOME = "role_when_outcome"
LEAKAGE_BY_KEYWORD = "header_keyword"
_NO_TYPE_EVIDENCE = ("empty", "mixed")
SCORE_DECIMALS = 4


@dataclass(frozen=True)
class HeaderInput:
    header: str
    inferred_type: str
    shown: bool = True  # False when the header was replaced by a position name


@dataclass(frozen=True)
class RoleResult:
    suggestion: dict[str, object] | None
    protected: bool
    leakage_suspect: bool
    leakage_basis: str | None
    unit_hint: str | None


@dataclass(frozen=True)
class _Candidate:
    role: Role
    order: int
    score: float
    evidence: tuple[str, ...]


def _header_score(
    normalised: str, tokens: tuple[str, ...], role: Role, dictionary: Dictionary
) -> tuple[float, str] | None:
    """The best rule that fires for any synonym of the role, as (score, rule name)."""
    scores = dictionary.scores
    best: tuple[float, str] | None = None
    for synonym in role.synonyms:
        found: tuple[float, str] | None = None
        if normalised == synonym:
            found = (scores["exact_synonym"], "exact_synonym")
        else:
            wanted, _ = tokens_of(synonym, dictionary)
            if not wanted or not tokens:
                continue
            if sorted(wanted) == sorted(tokens):
                found = (scores["token_set_equal"], "token_set_equal")
            elif len(wanted) < len(tokens) and tokens[-len(wanted) :] == wanted:
                found = (scores["token_suffix"], "token_suffix")
            elif all(token in tokens for token in wanted):
                coverage = len(wanted) / len(tokens)
                if coverage >= dictionary.min_subset_coverage:
                    found = (
                        scores["token_subset_base"]
                        + scores["token_subset_coverage_weight"] * coverage,
                        "token_subset",
                    )
        if found is not None and (best is None or found[0] > best[0]):
            best = found
    return best


def _candidates(
    item: HeaderInput, dictionary: Dictionary, parsing: ParsingSettings
) -> tuple[list[_Candidate], str | None]:
    if not item.shown:
        return [], None
    normalised = normalise_header(item.header)
    tokens, unit = tokens_of(normalised, dictionary)
    found: list[_Candidate] = []
    for order, role in enumerate(dictionary.roles):
        hit = _header_score(normalised, tokens, role, dictionary)
        if hit is None:
            continue
        score, rule = hit
        evidence = [rule]
        if item.inferred_type not in _NO_TYPE_EVIDENCE:
            if item.inferred_type in parsing.type_compatibility[role.expected_type]:
                score += dictionary.scores["type_agrees"]
                evidence.append("type_agrees")
            else:
                score += dictionary.scores["type_disagrees"]
                evidence.append("type_disagrees")
        score = round(min(1.0, max(0.0, score)), SCORE_DECIMALS)
        if score >= dictionary.bands["low"]:
            found.append(_Candidate(role, order, score, tuple(evidence)))
    found.sort(key=lambda candidate: (-candidate.score, candidate.order))
    return found, unit


def _band(score: float, dictionary: Dictionary) -> str:
    return next(band for band in BANDS if score >= dictionary.bands[band])


def _assign(ranked: list[list[_Candidate]]) -> list[int | None]:
    """Each column takes its best role. A role that one column may hold goes to the best
    scoring column, and the others fall to their next candidate. Ties go to the earlier column."""
    choice: list[int | None] = [0 if candidates else None for candidates in ranked]
    changed = True
    while changed:
        changed = False
        holders: dict[str, list[int]] = {}
        for column, pick in enumerate(choice):
            if pick is not None and not ranked[column][pick].role.multiple:
                holders.setdefault(ranked[column][pick].role.id, []).append(column)
        for columns in holders.values():
            if len(columns) < 2:
                continue
            winner = min(columns, key=lambda c: (-ranked[c][choice[c]].score, c))  # type: ignore[index]
            for column in columns:
                if column != winner:
                    following = choice[column] + 1  # type: ignore[operator]
                    choice[column] = following if following < len(ranked[column]) else None
                    changed = True
    return choice


def _keyword_hit(header: str, dictionary: Dictionary) -> bool:
    """A leakage keyword equals one token, or a run of whole tokens, of the header."""
    plain = raw_tokens(normalise_header(header))
    aliased = [dictionary.token_aliases.get(token, token) for token in plain]
    for keyword in dictionary.leakage_keywords:
        wanted = keyword.split("_")
        for tokens in (plain, aliased):
            for start in range(len(tokens) - len(wanted) + 1):
                if tokens[start : start + len(wanted)] == wanted:
                    return True
    return False


def suggest_roles(
    headers: list[HeaderInput],
    dictionary: Dictionary,
    parsing: ParsingSettings,
    *,
    outcome_meaning: str | None = None,
) -> list[RoleResult]:
    """One result per header, in order. Every flag here is a suggestion a person can change."""
    ranked: list[list[_Candidate]] = []
    units: list[str | None] = []
    for item in headers:
        candidates, unit = _candidates(item, dictionary, parsing)
        ranked.append(candidates)
        units.append(unit)
    choice = _assign(ranked)

    results: list[RoleResult] = []
    for item, candidates, pick, unit in zip(headers, ranked, choice, units, strict=True):
        suggestion: dict[str, object] | None = None
        role: Role | None = None
        if pick is not None:
            chosen = candidates[pick]
            role = chosen.role
            others = [c for index, c in enumerate(candidates) if index != pick]
            suggestion = {
                "role": role.id,
                "score": chosen.score,
                "band": _band(chosen.score, dictionary),
                "evidence": list(chosen.evidence),
                "alternatives": [
                    {"role": other.role.id, "score": other.score}
                    for other in others[: dictionary.max_alternatives]
                ],
                "unit_hint": unit,
            }
        basis: str | None = None
        if role is not None and role.leakage_suspect:
            basis = LEAKAGE_BY_ROLE
        elif role is not None and outcome_meaning in role.leakage_when_outcome:
            basis = LEAKAGE_BY_OUTCOME
        elif item.shown and _keyword_hit(item.header, dictionary):
            basis = LEAKAGE_BY_KEYWORD
        results.append(
            RoleResult(
                suggestion=suggestion,
                protected=role is not None and role.protected,
                leakage_suspect=basis is not None,
                leakage_basis=basis,
                unit_hint=unit if suggestion is not None else None,
            )
        )
    return results
