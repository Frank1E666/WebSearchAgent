"""Verify final-answer structure and task-local citation provenance, not entailment."""
import json

from evidence_store import EvidenceError


class AnswerValidationError(ValueError):
    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise AnswerValidationError("duplicate_json_key")
        value[key] = item
    return value


def validate_final_answer(raw, store, *, checked_urls, returned_evidence_ids,
                          source_urls=None, citation_protocol="quotes_v1"):
    """Require an actual source read and quotes from its returned evidence.

    Source IDs are resolved by the trusted supplied-page harness. Live search
    answers instead cite evidence IDs already returned by Visit or Recall.
    """
    if citation_protocol not in {"quotes_v1", "evidence_ids_v1"}:
        raise AnswerValidationError("unknown_citation_protocol")
    try:
        answer = json.loads(raw, object_pairs_hook=_unique_object)
    except json.JSONDecodeError as error:
        raise AnswerValidationError("final_answer_not_json") from error
    if (not isinstance(answer, dict) or set(answer) != {"answer", "abstain", "citations"}
            or not isinstance(answer["answer"], str)
            or type(answer["abstain"]) is not bool
            or not isinstance(answer["citations"], list)):
        raise AnswerValidationError("final_answer_schema")
    if not checked_urls:
        raise AnswerValidationError("answer_without_source_read")
    if answer["abstain"]:
        if answer["answer"].strip() not in {"", "INSUFFICIENT_EVIDENCE"}:
            raise AnswerValidationError("abstention_answer_conflict")
    elif not answer["answer"].strip():
        raise AnswerValidationError("final_answer_empty")
    elif not answer["citations"]:
        raise AnswerValidationError("answer_without_citations")

    if citation_protocol == "evidence_ids_v1":
        return _materialize_answer(answer, store, checked_urls=checked_urls,
                                   returned_evidence_ids=returned_evidence_ids,
                                   source_urls=source_urls)

    citations = []
    for citation in answer["citations"]:
        if (not isinstance(citation, dict)
                or set(citation) not in ({"evidence_id", "quote"}, {"source_id", "quote"})
                or not isinstance(citation.get("quote"), str)
                or not citation["quote"].strip()):
            raise AnswerValidationError("citation_schema")
        reference = citation.get("evidence_id", citation.get("source_id"))
        if not isinstance(reference, str) or not reference:
            raise AnswerValidationError("citation_reference_empty")
        url = None
        if "source_id" in citation:
            if source_urls is None or reference not in source_urls:
                raise AnswerValidationError("unknown_source_id")
            url = source_urls[reference]
            if url not in checked_urls:
                raise AnswerValidationError("citation_source_not_checked")
        try:
            resolved = store.resolve_citation(
                citation["quote"], evidence_ids=returned_evidence_ids,
                evidence_id=citation.get("evidence_id"), url=url)
        except EvidenceError as error:
            raise AnswerValidationError(str(error)) from error
        if resolved["url"] not in checked_urls:
            raise AnswerValidationError("citation_source_not_checked")
        if "source_id" in citation:
            resolved["source_id"] = reference
        citations.append(resolved)
    return {"passed": True, "status": "validated", "run_id": store.run_id,
            "policy": "task_returned_evidence_v1", "abstain": answer["abstain"],
            "checked_source_count": len(checked_urls), "citations": citations,
            "semantic_validation": "not_performed_exact_source_only"}


def _materialize_answer(answer, store, *, checked_urls, returned_evidence_ids,
                        source_urls):
    """Keep model selection and executor-generated citations as distinct data."""
    citations, selected = [], set()
    for citation in answer["citations"]:
        if not isinstance(citation, dict) or set(citation) != {"evidence_id"}:
            raise AnswerValidationError("citation_schema")
        evidence_id = citation["evidence_id"]
        if not isinstance(evidence_id, str) or not evidence_id.strip():
            raise AnswerValidationError("citation_reference_empty")
        if evidence_id in selected:
            raise AnswerValidationError("duplicate_evidence_id")
        selected.add(evidence_id)
        try:
            resolved = store.materialize_citation(evidence_id, evidence_ids=returned_evidence_ids)
        except EvidenceError as error:
            raise AnswerValidationError(str(error)) from error
        if resolved["url"] not in checked_urls:
            raise AnswerValidationError("citation_source_not_checked")
        if source_urls is not None:
            matches = [source_id for source_id, url in source_urls.items() if url == resolved["url"]]
            if not matches:
                raise AnswerValidationError("citation_source_not_in_supplied_sources")
            if len(matches) != 1:
                raise AnswerValidationError("ambiguous_source_url")
            resolved["source_id"] = matches[0]
        citations.append(resolved)
    return {"passed": True, "status": "validated", "run_id": store.run_id,
            "policy": "task_returned_evidence_ids_v2", "citation_protocol": "evidence_ids_v1",
            "abstain": answer["abstain"], "checked_source_count": len(checked_urls),
            "citations": citations, "model_answer": answer,
            "materialized_answer": {"answer": answer["answer"], "abstain": answer["abstain"],
                                    "citations": citations},
            "semantic_validation": "not_performed_exact_source_only"}
