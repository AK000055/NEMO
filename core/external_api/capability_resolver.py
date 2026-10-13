"""
core/external_api/capability_resolver.py
==========================================
NEMO Phase 22B -- Capability Resolution

Given a user goal or capability description, identifies relevant operations
from validated API contracts.

Algorithm:
  1. Normalise the query (lowercase, collapse whitespace).
  2. Score each operation across multiple evidence fields:
       - operation_id       (weight 1.0)
       - summary            (weight 0.9)
       - path               (weight 0.7)
       - tags               (weight 0.7)
       - description        (weight 0.5)
       - parameters         (weight 0.4)
       - api_title          (weight 0.3)
  3. Score = max SequenceMatcher ratio across fields × weight.
  4. Exact substring match → +0.15 bonus on that field.
  5. Rank by score descending, break ties by operation_id lexicographic.
  6. Apply threshold (default 0.30) to exclude weak matches.
  7. Detect ambiguity when top-2 scores differ by < 0.05.
  8. Report insufficient evidence when no candidate meets threshold.

IMPORTANT DISCLAIMERS (architectural invariants):
  CAPABILITY_MATCH_DOES_NOT_IMPLY_EXECUTABILITY = True
  VALIDATED_CONTRACT_DOES_NOT_IMPLY_AUTHORIZATION = True
  HTTP_METHOD_IS_NOT_AUTHORITATIVE_FOR_SIDE_EFFECTS = True

  A resolution result is a CANDIDATE list.
  It does NOT authorise API execution.
  It does NOT prove the API is available or safe.
  It does NOT constitute a security review.

Security:
  - Query text is treated as UNTRUSTED input — normalised, not executed.
  - Contract descriptions are UNTRUSTED DATA — used only for scoring.
  - No network requests.
  - No LLM calls.
  - No dynamic execution: eval, exec are never invoked.
  - Results contain evidence citations so callers can audit matches.
"""

from __future__ import annotations

import logging
import re
from difflib import SequenceMatcher
from typing import Dict, List, Optional, Tuple

from core.external_api.contract_models import (
    ApiContractRecord,
    ApiOperation,
    CapabilityCandidate,
    CapabilityResolutionResult,
    ContractValidationStatus,
    MatchConfidence,
)
from core.external_api.normalizer import normalize_api_name

log = logging.getLogger("orbit.external_api.capability_resolver")

_DEFAULT_THRESHOLD  = 0.30
_DEFAULT_LIMIT      = 10
_AMBIGUITY_GAP      = 0.05   # top-2 within this range → ambiguous
_EXACT_BONUS        = 0.15   # bonus when query is exact substring of field
_MAX_QUERY_LEN      = 512    # truncate adversarially long queries

# Field weights: (field_getter, weight)
# Higher weight = stronger evidence signal
_FIELD_WEIGHTS: List[Tuple[str, float]] = [
    ("operation_id", 1.00),
    ("summary",      0.90),
    ("path",         0.70),
    ("tags_str",     0.70),
    ("description",  0.50),
    ("params_str",   0.40),
    ("api_title",    0.30),
]


class CapabilityResolver:
    """
    Deterministic, evidence-based capability resolver.

    Resolves a user goal against a set of validated ApiContractRecord objects.

    Usage
    -----
        resolver = CapabilityResolver()
        result = resolver.resolve(
            query="get current weather",
            contracts=[validated_contract],
        )
        for candidate in result.candidates:
            print(candidate.operation.operation_id, candidate.score)

    CAPABILITY_MATCH_DOES_NOT_IMPLY_EXECUTABILITY = True.
    """

    def resolve(
        self,
        query: str,
        contracts: List[ApiContractRecord],
        limit: int = _DEFAULT_LIMIT,
        threshold: float = _DEFAULT_THRESHOLD,
        require_validated: bool = True,
    ) -> CapabilityResolutionResult:
        """
        Resolve a capability query against validated contracts.

        Parameters
        ----------
        query : str
            User goal or capability description.  UNTRUSTED — normalised.
        contracts : List[ApiContractRecord]
            Contracts to search.  Only VALIDATED contracts are searched
            when require_validated=True.
        limit : int
            Maximum number of candidates to return.
        threshold : float
            Minimum score to include a candidate.
        require_validated : bool
            If True (default), skip contracts not in VALIDATED status.
            If False, also search PARSED contracts (lower confidence).

        Returns
        -------
        CapabilityResolutionResult
            Always returned, never raises.
            Candidates are sorted by score descending, then operation_id.
        """
        result = CapabilityResolutionResult(query=query)

        if not query or not query.strip():
            result.insufficient_evidence = True
            result.resolution_notes.append("Empty query — cannot resolve.")
            return result

        # Sanitise and normalise query
        norm_query = _normalise_query(query)
        query_tokens = _tokenise(norm_query)

        # Filter contracts
        searchable: List[ApiContractRecord] = []
        skipped_invalid = 0
        skipped_no_ops  = 0

        for contract in contracts:
            if require_validated:
                if contract.validation_status != ContractValidationStatus.VALIDATED:
                    skipped_invalid += 1
                    continue
            elif contract.validation_status in (
                ContractValidationStatus.NOT_RESOLVED,
                ContractValidationStatus.UNAVAILABLE,
                ContractValidationStatus.INVALID,
                ContractValidationStatus.UNSUPPORTED,
            ):
                skipped_invalid += 1
                continue

            if not contract.operations:
                skipped_no_ops += 1
                continue
            searchable.append(contract)

        if skipped_invalid > 0:
            result.resolution_notes.append(
                f"{skipped_invalid} contract(s) skipped — not validated."
            )
        if skipped_no_ops > 0:
            result.resolution_notes.append(
                f"{skipped_no_ops} contract(s) skipped — no operations extracted."
            )

        if not searchable:
            result.insufficient_evidence = True
            result.resolution_notes.append(
                "No validated contracts with operations available."
            )
            return result

        # Score all operations
        scored: List[Tuple[float, CapabilityCandidate]] = []

        for contract in searchable:
            for op in contract.operations:
                score, evidence = _score_operation(
                    norm_query, query_tokens, op, contract
                )
                if score >= threshold:
                    confidence = _score_to_confidence(score)
                    candidate = CapabilityCandidate(
                        operation=op,
                        contract=contract,
                        score=round(score, 4),
                        confidence=confidence,
                        match_evidence=evidence,
                        is_exact=(score >= 0.95),
                    )
                    scored.append((score, candidate))

        if not scored:
            result.insufficient_evidence = True
            result.resolution_notes.append(
                f"No operations matched query {query[:60]!r} "
                f"at threshold {threshold}."
            )
            return result

        # Sort: score DESC, then operation_id ASC for determinism
        scored.sort(key=lambda x: (-x[0], x[1].operation.operation_id))

        # Ambiguity detection
        if len(scored) >= 2:
            top_score  = scored[0][0]
            next_score = scored[1][0]
            if (top_score - next_score) < _AMBIGUITY_GAP:
                result.is_ambiguous = True
                result.resolution_notes.append(
                    f"Multiple candidates within {_AMBIGUITY_GAP} of top score "
                    f"({top_score:.3f} vs {next_score:.3f}) — result is ambiguous."
                )

        result.candidates = [c for _, c in scored[:limit]]
        log.info(
            "[CAP_RESOLVER] Query %r → %d candidates (ambiguous=%s threshold=%.2f)",
            query[:60],
            len(result.candidates),
            result.is_ambiguous,
            threshold,
        )
        return result

    def resolve_for_catalog(
        self,
        query: str,
        catalog_id: str,
        contracts: List[ApiContractRecord],
        **kwargs,
    ) -> CapabilityResolutionResult:
        """
        Resolve a capability query restricted to a specific catalog entry.

        Parameters
        ----------
        catalog_id : str
            Only contracts with this catalog_id are searched.
        """
        filtered = [c for c in contracts if c.catalog_id == catalog_id]
        result = self.resolve(query=query, contracts=filtered, **kwargs)
        if not filtered:
            result.resolution_notes.insert(
                0, f"No contracts found for catalog_id={catalog_id!r}."
            )
        return result


# =============================================================================
# Scoring internals
# =============================================================================


def _normalise_query(query: str) -> str:
    """Normalise query: lowercase, collapse whitespace, truncate."""
    q = query.strip()[:_MAX_QUERY_LEN]
    return normalize_api_name(q)


def _tokenise(text: str) -> List[str]:
    """Split text into word tokens of length >= 2."""
    return [t for t in re.split(r"[\s_\-./]+", text) if len(t) >= 2]


def _sim(a: str, b: str) -> float:
    """SequenceMatcher ratio, cached-friendly."""
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def _field_score(query: str, tokens: List[str], field_val: str) -> float:
    """
    Compute score for a single field:
      max(sim(query, field), max(sim(tok, field) for tok in tokens))
      + EXACT_BONUS if query is substring of field.
    """
    if not field_val:
        return 0.0
    fv = field_val.lower()
    base = max(
        _sim(query, fv),
        *[_sim(tok, fv) for tok in tokens] if tokens else [0.0],
    )
    if query in fv or any(tok in fv for tok in tokens):
        base = min(1.0, base + _EXACT_BONUS)
    return base


def _score_operation(
    norm_query: str,
    tokens: List[str],
    op: ApiOperation,
    contract: ApiContractRecord,
) -> Tuple[float, List[str]]:
    """
    Score one operation against the query.

    Returns (final_score, evidence_list).
    """
    # Build searchable fields
    tags_str   = " ".join(op.tags)
    params_str = " ".join(p.name for p in op.parameters)
    path_clean = op.path.replace("/", " ").replace("{", "").replace("}", "")

    field_vals: Dict[str, str] = {
        "operation_id": op.operation_id,
        "summary":      op.summary,
        "path":         path_clean,
        "tags_str":     tags_str,
        "description":  op.description,
        "params_str":   params_str,
        "api_title":    contract.api_title,
    }

    best_score = 0.0
    evidence: List[str] = []

    for field_name, weight in _FIELD_WEIGHTS:
        fval = field_vals.get(field_name, "")
        fs   = _field_score(norm_query, tokens, fval)
        weighted = fs * weight
        if weighted > 0.01:
            evidence.append(
                f"{field_name}={fval[:40]!r} score={fs:.2f} "
                f"weighted={weighted:.2f}"
            )
        if weighted > best_score:
            best_score = weighted

    return best_score, evidence[:8]   # Cap evidence list length


def _score_to_confidence(score: float) -> MatchConfidence:
    if score >= 0.85:
        return MatchConfidence.EXACT
    if score >= 0.65:
        return MatchConfidence.HIGH
    if score >= 0.45:
        return MatchConfidence.MEDIUM
    if score >= 0.30:
        return MatchConfidence.LOW
    return MatchConfidence.INSUFFICIENT
