"""Deterministic source checks. Semantic correctness stays pending human review."""
import re
import unicodedata


def normalize_answer(text):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text).strip()).casefold()


def quote_ranges(text, quote):
    start = text.find(quote)
    while start >= 0:
        yield start, start + len(quote)
        start = text.find(quote, start + 1)


def score_case(case, prediction, sources, *, execution_status=None):
    valid = (isinstance(prediction, dict)
             and isinstance(prediction.get("answer"), str)
             and type(prediction.get("abstain")) is bool
             and isinstance(prediction.get("citations"), list)
             and all(isinstance(c, dict) and isinstance(c.get("source_id"), str)
                     and isinstance(c.get("quote"), str) for c in prediction["citations"]))
    if not valid:
        return {"protocol_valid": False, "answer_exact_match": None,
                "abstention_correct": None, "citation_source_valid_rate": None,
                "citation_count": 0, "annotated_evidence_coverage": None,
                "semantic_support_status": "not_scorable_invalid_output"}
    # The executor's stopped envelope is a valid result format, not a model
    # refusal grounded in the source. Keep it in the denominator as unsuccessful.
    if execution_status in {"stopped", "failed"} or prediction.get("answer_origin") == "executor":
        return {"protocol_valid": True, "execution_completed": False,
                "answer_exact_match": False if case["answer_type"] != "explanation" else None,
                "abstention_correct": False, "citation_source_valid_rate": None,
                "citation_count": 0, "annotated_evidence_coverage": None,
                "semantic_support_status": "not_a_model_answer_executor_stopped"}
    answer = prediction["answer"]
    abstain = prediction["abstain"]
    conflict = abstain and normalize_answer(answer) not in {"", "insufficient_evidence"}
    exact = None
    if case["answer_type"] == "short_answer":
        exact = (not abstain and normalize_answer(answer) in
                 {normalize_answer(alias) for alias in case["answer_aliases"]})
    elif case["answer_type"] == "unanswerable":
        exact = abstain and not conflict
    checks, spans = [], []
    for citation in prediction["citations"]:
        source_id, quote = citation["source_id"], citation["quote"]
        ranges = (list(quote_ranges(sources[source_id]["text"], quote))
                  if source_id in case["source_ids"] and quote.strip() else [])
        checks.append(bool(ranges))
        spans.extend((source_id, start, end) for start, end in ranges)
    groups = {e["group"] for e in case["evidence"]}
    covered = {e["group"] for e in case["evidence"]
               if any(source_id == e["source_id"] and start <= e["start"] and end >= e["end"]
                      for source_id, start, end in spans)}
    return {
        "protocol_valid": not conflict, "protocol_conflict": conflict, "execution_completed": True,
        "answer_exact_match": exact,
        "abstention_correct": (abstain == (not case["answerable"])) and not conflict,
        "citation_count": len(checks), "source_valid_citation_count": sum(checks),
        "citation_source_valid_rate": sum(checks) / len(checks) if checks else None,
        "citation_characters": sum(len(c["quote"]) for c in prediction["citations"]),
        "required_evidence_groups": len(groups), "covered_evidence_groups": sorted(covered),
        "annotated_evidence_coverage": len(covered) / len(groups) if groups else None,
        "semantic_support_status": "pending_human_review",
        "scoring_limit": "Source presence/annotated span overlap is not entailment. "
                         "Exact match is lexical and may reject correct paraphrases; long quotes may inflate coverage.",
    }
