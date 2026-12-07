"""Read-only, fail-closed checks for a recorded live stage and its semantic review.

Review files bind the complete evidence manifest. They declare reviewer_kind
(`human` or `independent_assistant`), overall_acceptable_for_next_stage,
required_correct_arms, and one row per planned case/arm. Each row declares a
reviewer, three boolean judgments (answer_correct, citation_entails_answer,
acceptable_for_next_stage), and notes. Accepted baseline abstentions need not
be correct; required_correct_arms makes a pilot's success criterion explicit.
This checks recorded provenance, not provider authenticity or spending consent.
"""
from collections import Counter
import hashlib
import json
from pathlib import Path

from evidence_store import EvidenceStore
from final_answer import validate_final_answer


def _object(value):
    return value if isinstance(value, dict) else {}


def _integer(value):
    return type(value) is int and value >= 0


def _synthetic(value):
    if isinstance(value, dict):
        return value.get("synthetic_fixture") is True or any(_synthetic(v) for v in value.values())
    if isinstance(value, list):
        return any(_synthetic(v) for v in value)
    return False


def _returned_state(events, inputs):
    """Rebuild eligibility from tool payloads actually sent back to the model."""
    payloads, tool_names = {}, {}
    for request in inputs:
        for message in _object(request).get("messages", []):
            if message.get("role") == "assistant":
                for call in message.get("tool_calls") or []:
                    tool_names[call["id"]] = call["function"]["name"]
            elif message.get("role") == "tool":
                call_id, content = message.get("tool_call_id"), message.get("content")
                if call_id in payloads and payloads[call_id] != content:
                    raise ValueError("tool payload changed between model inputs")
                payloads[call_id] = content
    checked, returned, excerpts = set(), set(), []
    for event in events:
        if event.get("phase") != "returned":
            continue
        call_id, tool = event.get("tool_call_id"), event.get("tool_name")
        raw = payloads.get(call_id)
        if (not isinstance(raw, str) or tool_names.get(call_id) != tool
                or hashlib.sha256(raw.encode("utf-8")).hexdigest() != event.get("result_sha256")):
            raise ValueError("returned event does not match model-visible tool payload")
        payload = json.loads(raw)
        urls, ids = set(), set()
        if tool == "visit" and isinstance(payload, dict):
            for page in payload.get("pages", [payload]):
                if (isinstance(page, dict) and page.get("status") in {"partial", "complete"}
                        and _object(page.get("coverage")).get("processed_chunks")
                        and isinstance(page.get("url"), str)):
                    urls.add(page["url"])
                    ids.update(e["evidence_id"] for e in page.get("evidence", []) if "evidence_id" in e)
                    excerpts.extend({"evidence_id": e["evidence_id"], "url": page["url"],
                                     "snapshot_sha256": page["snapshot_sha256"],
                                     "start": e["start"], "end": e["end"], "quote": e["quote"], "whole_span": True}
                                    for e in page.get("evidence", []) if "evidence_id" in e)
        elif tool == "recall" and isinstance(payload, dict) and payload.get("status") == "ok":
            if isinstance(payload.get("evidence_id"), str):
                ids.add(payload["evidence_id"])
                excerpts.append({"evidence_id": payload["evidence_id"], "url": payload["url"],
                                 "snapshot_sha256": payload["snapshot_sha256"],
                                 "start": payload["text_start"], "end": payload["text_end"],
                                 "quote": payload["text"], "whole_span": False})
        if sorted(urls) != event.get("checked_urls") or sorted(ids) != event.get("returned_evidence_ids"):
            raise ValueError("returned eligibility differs from tool payload")
        checked.update(urls)
        returned.update(ids)
    return checked, returned, excerpts


def _supplied_source_urls(inputs):
    """Use the original public source manifest, never model-selected source IDs."""
    first = next((r for r in inputs if r.get("purpose") in {"main", "main_final"}), {})
    for message in first.get("messages", []):
        content = message.get("content")
        marker = "\nSupplied sources: "
        if message.get("role") == "user" and isinstance(content, str) and marker in content:
            sources, _ = json.JSONDecoder().raw_decode(content.split(marker, 1)[1])
            result = {item["source_id"]: item["url"] for item in sources}
            if (len(result) != len(sources) or len(set(result.values())) != len(result)
                    or not all(isinstance(k, str) and isinstance(v, str) for k, v in result.items())):
                raise ValueError("invalid supplied source manifest")
            return result
    raise ValueError("missing supplied source manifest in model inputs")


def audit_stage(stage_dir, *, review_path=None):
    """Return an audit without modifying evidence or making network calls.

    A missing review never permits the next stage. `structural_passed` is useful
    for explicitly synthetic unit fixtures; those cannot pass the live gate.
    Absolute stored paths must still resolve inside the supplied stage directory.
    """
    root = Path(stage_dir).resolve()
    reasons, provenance_reasons, manifest, parsed = [], [], {}, {}

    def fail(message):
        if message not in reasons:
            reasons.append(message)

    def local(value, label):
        if not isinstance(value, str) or not value:
            fail(f"{label}: missing evidence path")
            return None
        path = Path(value)
        path = (path if path.is_absolute() else root / path).resolve()
        if not path.is_relative_to(root):
            fail(f"{label}: evidence path outside stage: {path}")
            return None
        return path

    def read(path, *, jsonl=False):
        if path is None:
            return [] if jsonl else {}
        name = path.relative_to(root).as_posix()
        if name in parsed:
            return parsed[name]
        try:
            raw = path.read_bytes()
            manifest[name] = hashlib.sha256(raw).hexdigest()
            content = raw.decode("utf-8-sig")
            value = ([json.loads(line) for line in content.splitlines() if line.strip()]
                     if jsonl else json.loads(content))
            if not isinstance(value, list if jsonl else dict):
                raise ValueError("expected JSON lines" if jsonl else "expected JSON object")
        except (OSError, UnicodeError, ValueError) as error:
            fail(f"read_error: {path}: {type(error).__name__}: {error}")
            value = [] if jsonl else {}
        parsed[name] = value
        return value

    plan = read(root / "plan.json")
    records = read(root / "records.jsonl", jsonl=True)
    summary = read(root / "summary.json")
    if (root / "batch_stop.json").exists():
        read(root / "batch_stop.json")
        fail("batch_stop.json exists")
    if plan.get("mode") != "live" or summary.get("mode") != "live":
        fail("plan and summary must both report live mode")
    if summary.get("quality_evaluation_performed") is not True:
        fail("summary has no live quality evaluation")
    if summary.get("batch_stop_reason") is not None:
        fail("summary reports a batch stop")
    if not isinstance(summary.get("checks"), dict) or not summary["checks"] or any(
            value is not True for value in _object(summary.get("checks")).values()):
        fail("summary checks are incomplete or failed")
    citation_protocol = plan.get("citation_protocol", "quotes_v1")
    if citation_protocol not in {"quotes_v1", "evidence_ids_v1"}:
        fail("unsupported plan citation_protocol")

    cases, arms = plan.get("case_ids"), plan.get("arms")
    if not isinstance(cases, list) or not cases or any(not isinstance(x, str) or not x for x in cases):
        fail("plan case_ids must be a nonempty string list")
        cases = []
    if not isinstance(arms, list) or not arms or any(not isinstance(x, str) or not x for x in arms):
        fail("plan arms must be a nonempty string list")
        arms = []
    if len(set(cases)) != len(cases) or len(set(arms)) != len(arms):
        fail("plan contains duplicate cases or arms")
    expected = {(case, arm) for case in cases for arm in arms}
    actual = Counter((r.get("case_id"), r.get("arm")) for r in records if isinstance(r, dict)
                     and isinstance(r.get("case_id"), str) and isinstance(r.get("arm"), str))
    if set(actual) != expected or any(n != 1 for n in actual.values()) or len(records) != len(expected):
        fail("records must contain every planned case/arm exactly once")
    if plan.get("trials") != len(expected) or summary.get("completed_trials") != len(records):
        fail("plan or summary trial count mismatch")

    # Bind every actual run file, including raw SDK responses, action traces,
    # page snapshots and ledgers. Audit/review outputs are outside runs, so this
    # remains stable when an audit or a review is added later.
    runs = root / "runs"
    if not runs.is_dir():
        fail(f"missing run evidence directory: {runs}")
    else:
        for candidate in sorted(runs.rglob("*")):
            if not candidate.is_file():
                continue
            path = local(str(candidate), "run file")
            if path is None:
                continue
            name = path.relative_to(root).as_posix()
            try:
                manifest[name] = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError as error:
                fail(f"read_error: {path}: {type(error).__name__}: {error}")

    rows, total_calls, used_ledgers, used_responses = [], 0, set(), set()
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            fail(f"record {index}: not an object")
            continue
        case, arm = record.get("case_id"), record.get("arm")
        label = f"{case}/{arm}"
        before = len(reasons)
        if record.get("provider_kind") != "live":
            provenance_reasons.append(f"{label}: provider is not live")
        if record.get("quality_evaluation_performed") is not True:
            fail(f"{label}: no live quality evaluation")
        for record_key, plan_key in (("model", "model"), ("tool_protocol", "tool_protocol"),
                                     ("limits", "limits_per_trial")):
            if record.get(record_key) != plan.get(plan_key) or record.get(record_key) is None:
                fail(f"{label}: {record_key} differs from plan")
        if record.get("citation_protocol", "quotes_v1") != citation_protocol:
            fail(f"{label}: citation_protocol differs from plan")
        if record.get("answer_origin") != "model" or record.get("execution_status") != "finished":
            fail(f"{label}: final answer was not completed by model")
        if record.get("parse_error") is not None or not isinstance(record.get("prediction"), dict):
            fail(f"{label}: final prediction is invalid")
        execution = _object(record.get("execution_audit"))
        if execution.get("valid") is not True:
            fail(f"{label}: execution_audit.valid is not true")
        if _object(record.get("final_answer_validation")).get("passed") is not True:
            fail(f"{label}: final_answer_validation.passed is not true")
        events = read(local(execution.get("path"), f"{label} execution audit"), jsonl=True)
        if not events or execution.get("event_count") != len(events):
            fail(f"{label}: action trace is missing or event_count differs")
        inputs = read(local(record.get("model_input_trace"), f"{label} model inputs"), jsonl=True)
        for value in record.get("page_result_paths", []):
            page = read(local(value, f"{label} page result"))
            snapshot = local(page.get("snapshot_path"), f"{label} page snapshot")
            if snapshot is not None:
                name = snapshot.relative_to(root).as_posix()
                if manifest.get(name) != page.get("snapshot_sha256") or name not in manifest:
                    fail(f"{label}: page snapshot hash mismatch or missing file: {snapshot}")
            if _object(page.get("coverage")).get("failed_chunks", 0):
                fail(f"{label}: reader has failed chunks")

        runtime = _object(record.get("runtime"))
        ledger_path = local(runtime.get("result_path"), f"{label} runtime ledger")
        ledger = read(ledger_path)
        if ledger_path in used_ledgers:
            fail(f"{label}: runtime ledger reused by multiple trials")
        used_ledgers.add(ledger_path)
        for key in ("run_id", "status", "stop_reason", "call_count", "accounted_tokens", "calls"):
            if runtime.get(key) != ledger.get(key) or key not in ledger:
                fail(f"{label}: runtime ledger differs for {key}")
        calls = runtime.get("calls")
        if not isinstance(calls, list) or not calls:
            fail(f"{label}: missing SDK call ledger")
            calls = []
        total_calls += len(calls)
        if runtime.get("call_count") != len(calls):
            fail(f"{label}: call_count differs from ledger entries")
        if runtime.get("status") != "finished" or runtime.get("stop_reason") is not None:
            fail(f"{label}: runtime stopped or failed")
        if any(runtime.get(key) != 0 for key in ("usage_unknown_count", "in_flight_count", "in_flight_reservation")):
            fail(f"{label}: unknown usage or calls still in flight")
        call_limit = _object(plan.get("limits_per_trial")).get("task_calls")
        token_limit = _object(plan.get("limits_per_trial")).get("task_tokens_estimate")
        if not _integer(call_limit) or len(calls) > call_limit:
            fail(f"{label}: task call limit missing or exceeded")
        total_tokens, request_ids, final_responses = 0, set(), []
        for call_index, item in enumerate(calls):
            call = _object(item)
            request_id = call.get("request_id")
            call_label = f"{label} call {call_index + 1}"
            if not isinstance(request_id, str) or request_id in request_ids:
                fail(f"{call_label}: missing or duplicate request_id")
            else:
                request_ids.add(request_id)
            usage = _object(call.get("provider_usage"))
            tokens = [usage.get(k) for k in ("prompt_tokens", "completion_tokens", "total_tokens")]
            accounted, reserved = call.get("accounted_tokens"), call.get("reserved_estimate")
            if not all(_integer(v) for v in tokens) or sum(tokens[:2]) != tokens[2]:
                fail(f"{call_label}: unknown or inconsistent provider usage")
            if not _integer(accounted) or accounted != usage.get("total_tokens") or not _integer(reserved) or accounted > reserved:
                fail(f"{call_label}: usage exceeds reservation or differs from accounting")
            if _integer(accounted):
                total_tokens += accounted
            if call.get("model") != plan.get("model") or call.get("status") != "finished" or call.get("outcome") != "returned":
                fail(f"{call_label}: model call did not finish successfully")
            response_path = local(call.get("response_path"), f"{call_label} SDK response")
            raw = read(response_path)
            if response_path in used_responses:
                fail(f"{call_label}: SDK response reused")
            used_responses.add(response_path)
            response = _object(raw.get("response"))
            if (raw.get("kind") != "sdk_decoded_response_not_http_bytes" or raw.get("status") != "received"
                    or raw.get("requested_model") != call.get("model") or raw.get("purpose") != call.get("purpose")):
                fail(f"{call_label}: invalid SDK response provenance")
            if any(_object(response.get("usage")).get(k) != usage.get(k)
                   for k in ("prompt_tokens", "completion_tokens", "total_tokens")):
                fail(f"{call_label}: SDK response usage differs from ledger")
            choices = response.get("choices")
            if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
                fail(f"{call_label}: invalid SDK response choices")
            elif call.get("purpose") in {"main", "main_final"}:
                final_responses.append(choices[0])
        if runtime.get("accounted_tokens") != total_tokens or not _integer(token_limit) or total_tokens > token_limit:
            fail(f"{label}: aggregate token accounting or task limit mismatch")
        if not final_responses:
            fail(f"{label}: missing final main-model SDK response")
        else:
            final = final_responses[-1]
            message = _object(final.get("message"))
            content = message.get("content")
            if plan.get("tool_protocol") == "legacy" and isinstance(content, str) and "<answer>" in content:
                content = content.split("<answer>", 1)[1].split("</answer>", 1)[0]
            try:
                prediction = json.loads(content) if isinstance(content, str) else None
            except ValueError:
                prediction = None
            if final.get("finish_reason") != "stop" or message.get("tool_calls"):
                fail(f"{label}: final SDK response is not a completed answer")
            if citation_protocol == "evidence_ids_v1":
                validation = _object(record.get("final_answer_validation"))
                if (validation.get("citation_protocol") != citation_protocol
                        or validation.get("policy") != "task_returned_evidence_ids_v2"
                        or validation.get("model_answer") != prediction):
                    fail(f"{label}: SDK selection differs from recorded model_answer or protocol")
                # Every path is checked before EvidenceStore can read it. The
                # existing runtime directory is required; no audit creates it.
                conversion_start = len(reasons)
                if ledger_path is None or not ledger_path.parent.is_dir():
                    fail(f"{label}: missing materialization runtime directory")
                else:
                    index_path = ledger_path.parent / "evidence.json"
                    if index_path.exists():
                        index_path = local(str(index_path), f"{label} evidence index")
                        if index_path is not None and index_path.parent != ledger_path.parent:
                            fail(f"{label}: evidence index outside its task runtime")
                        evidence_index = read(index_path)
                    else:
                        evidence_index = {}
                    if evidence_index and evidence_index.get("run_id") != runtime.get("run_id"):
                        fail(f"{label}: evidence index belongs to another run")
                    entries = _object(evidence_index.get("evidence"))
                    for evidence_id, entry in entries.items():
                        snapshot = local(_object(entry).get("snapshot_path"), f"{label} evidence snapshot")
                        if snapshot is not None and not Path(entry["snapshot_path"]).is_absolute():
                            fail(f"{label}: evidence snapshot path must be absolute")
                        if snapshot is not None and not snapshot.is_relative_to(ledger_path.parent):
                            fail(f"{label}: evidence snapshot outside its task runtime")
                        identity = json.dumps([runtime.get("run_id"), _object(entry).get("url"),
                                               _object(entry).get("snapshot_sha256"),
                                               _object(entry).get("start"), _object(entry).get("end")], ensure_ascii=False)
                        expected_id = "ev_" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
                        if evidence_id != expected_id or _object(entry).get("evidence_id") != evidence_id:
                            fail(f"{label}: evidence index ID does not bind its task/source/span")
                    if len(reasons) == conversion_start:
                        try:
                            checked, returned, excerpts = _returned_state(events, inputs)
                            source_urls = _supplied_source_urls(inputs)
                            if (sorted(checked) != execution.get("checked_urls")
                                    or sorted(returned) != execution.get("returned_evidence_ids")):
                                raise ValueError("execution eligibility differs from returned trace")
                            for excerpt in excerpts:
                                entry = entries[excerpt["evidence_id"]]
                                start, end = excerpt["start"], excerpt["end"]
                                if (excerpt["url"] != entry["url"] or excerpt["snapshot_sha256"] != entry["snapshot_sha256"]
                                        or not entry["start"] <= start < end <= entry["end"]
                                        or excerpt["whole_span"] and (start, end) != (entry["start"], entry["end"])):
                                    raise ValueError("returned evidence metadata differs from index")
                                text = EvidenceStore._read_snapshot(entry["snapshot_path"], entry["snapshot_sha256"])
                                if text[start:end] != excerpt["quote"]:
                                    raise ValueError("returned evidence quote differs from snapshot")
                            store = EvidenceStore(ledger_path.parent, runtime["run_id"])
                            recomputed = validate_final_answer(
                                content, store, checked_urls=checked, returned_evidence_ids=returned,
                                source_urls=source_urls, citation_protocol="evidence_ids_v1")
                            materialized = recomputed["materialized_answer"]
                            if validation != recomputed:
                                fail(f"{label}: final validation differs from independently recomputed conversion")
                            if materialized != record.get("prediction"):
                                fail(f"{label}: materialized prediction differs from stored evidence")
                            saved = _object(record.get("raw_result"))
                            if (saved.get("model_answer_raw") != content
                                    or saved.get("citation_protocol") != citation_protocol
                                    or json.loads(saved.get("prediction", "null")) != materialized):
                                fail(f"{label}: saved raw/model/materialized result is inconsistent")
                        except (ValueError, KeyError, TypeError, OSError) as error:
                            fail(f"{label}: evidence ID conversion rejected: {error}")
            elif prediction != record.get("prediction"):
                fail(f"{label}: final SDK response does not match model prediction")
        rows.append({"case_id": case, "arm": arm, "answer_origin": record.get("answer_origin"),
                     "prediction": record.get("prediction"), "technical_passed": len(reasons) == before,
                     "reasons": reasons[before:]})

    if summary.get("real_model_calls") != total_calls or total_calls == 0:
        fail("summary real_model_calls mismatch or zero")
    structural_passed = not reasons
    if any(_synthetic(value) for value in (plan, records, summary, list(parsed.values()))):
        provenance_reasons.append("synthetic/offline fixture evidence cannot authorize a live stage")
    reasons.extend(message for message in dict.fromkeys(provenance_reasons) if message not in reasons)
    technical_passed = not reasons
    review_status = "missing"
    if review_path is None:
        reasons.append("semantic review is required before the next stage")
    else:
        review_file = Path(review_path).resolve()
        try:
            review = json.loads(review_file.read_text(encoding="utf-8-sig"))
            if not isinstance(review, dict):
                raise ValueError("expected JSON object")
        except (OSError, UnicodeError, ValueError) as error:
            fail(f"review read_error: {review_file}: {type(error).__name__}: {error}")
            review = {}
        review_start = len(reasons)
        if review.get("schema_version") != 1 or review.get("reviewer_kind") not in {"human", "independent_assistant"}:
            fail("review must declare schema_version=1 and an explicit reviewer_kind")
        if review.get("evidence_sha256") != manifest:
            fail("review evidence_sha256 does not match this stage")
        required = review.get("required_correct_arms")
        if not isinstance(required, list) or any(not isinstance(a, str) or a not in arms for a in required):
            fail("review required_correct_arms must explicitly list planned arms")
            required = []
        acceptance = _object(plan.get("stage_acceptance"))
        if required != acceptance.get("required_correct_arms"):
            fail("review required_correct_arms differs from plan.stage_acceptance")
        review_rows = review.get("rows")
        if not isinstance(review_rows, list):
            review_rows = []
        keys = []
        for row in review_rows:
            row = _object(row)
            key = (row.get("case_id"), row.get("arm"))
            if not all(isinstance(k, str) for k in key):
                fail("review row needs case_id and arm")
                continue
            keys.append(key)
            if not isinstance(row.get("reviewer"), str) or not row["reviewer"].strip() or not isinstance(row.get("notes"), str) or not row["notes"].strip():
                fail(f"review {key}: reviewer and substantive notes are required")
            if any(type(row.get(k)) is not bool for k in ("answer_correct", "citation_entails_answer", "acceptable_for_next_stage")):
                fail(f"review {key}: all judgments must be explicit booleans")
            if row.get("acceptable_for_next_stage") is not True:
                fail(f"review {key}: not acceptable for next stage")
            if key[1] in required and (row.get("answer_correct") is not True or row.get("citation_entails_answer") is not True):
                fail(f"review {key}: required correct arm did not pass answer and citation review")
            prediction = next((_object(r.get("prediction")) for r in records
                               if isinstance(r, dict) and (r.get("case_id"), r.get("arm")) == key), {})
            if (acceptance.get("non_abstaining_answers_require_supported_citations") is True
                    and prediction.get("abstain") is not True and row.get("citation_entails_answer") is not True):
                fail(f"review {key}: non-abstaining answer lacks supported citations")
        if set(keys) != expected or len(keys) != len(expected):
            fail("review must contain every planned case/arm exactly once")
        if review.get("overall_acceptable_for_next_stage") is not True:
            fail("review overall decision does not accept the next stage")
        review_status = "accepted" if len(reasons) == review_start else "rejected"
    passed = technical_passed and review_status == "accepted"
    return {"schema_version": 1, "stage_dir": str(root), "plan": plan,
            "structural_passed": structural_passed, "technical_passed": technical_passed,
            "passed": passed, "stage2_allowed": passed, "review_status": review_status,
            "reasons": reasons, "evidence_sha256": dict(sorted(manifest.items())), "rows": rows}


def validate_prerequisite(stage_dir, review_path, current_plan):
    """Require a reviewed first stage under the identical experimental contract."""
    audit = audit_stage(stage_dir, review_path=review_path)
    if not audit["stage2_allowed"]:
        raise ValueError("Prerequisite stage rejected: " + "; ".join(audit["reasons"][:5]))
    previous = audit["plan"]
    differences = []
    if previous.get("stage") != "first":
        differences.append("prerequisite plan.stage must be first")
    for key in ("model", "tool_protocol", "limits_per_trial", "completion_policy", "source_sha256", "stage_acceptance"):
        if not previous.get(key) or previous.get(key) != current_plan.get(key):
            differences.append(f"{key} differs or is missing")
    if previous.get("citation_protocol", "quotes_v1") != current_plan.get("citation_protocol", "quotes_v1"):
        differences.append("citation_protocol differs")
    fingerprint = _object(previous.get("dataset")).get("fingerprint")
    if not fingerprint or fingerprint != _object(current_plan.get("dataset")).get("fingerprint"):
        differences.append("dataset fingerprint differs or is missing")
    previous_cases, current_cases = previous.get("case_ids", []), current_plan.get("case_ids", [])
    if (not isinstance(current_cases, list) or not current_cases or
            any(not isinstance(case, str) for case in current_cases)):
        differences.append("current case_ids are invalid")
    elif set(previous_cases) & set(current_cases):
        differences.append("stage case_ids overlap")
    if previous.get("arms") != current_plan.get("arms"):
        differences.append("arms differ")
    if differences:
        raise ValueError("Prerequisite contract rejected: " + "; ".join(differences))
    return audit
