import asyncio
import json
import os
import re
from datetime import datetime
from typing import Any, Dict

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from run_context import RunContext

try:
    from dotenv import load_dotenv

    load_dotenv()
except Exception:
    pass

try:
    # Reuse contest normalization from utils before streaming chunks.
    from utils.extract_submit import normalize as normalize_answer
except Exception:
    # Safe fallback if utils import is unavailable.
    def normalize_answer(text: str) -> str:
        return (text or "").strip().lower()


class InvokeRequest(BaseModel):
    question: str = Field(..., min_length=1)
    include_evidence: bool = Field(False, strict=True, description="Return source quotes with JSON answers.")


app = FastAPI(title="WebSearchAgent LangStudio", version="1.0.0")
REQUEST_TIMEOUT_SECONDS = float(os.getenv("RUN_TIMEOUT_SECONDS", "570"))
PING_INTERVAL_SECONDS = 5.0


def _build_agent():
    try:
        from prompt import NATIVE_SYSTEM_PROMPT as SYSTEM_PROMPT_MULTI
        from prompt import NATIVE_USER_PROMPT as USER_PROMPT
        from react_agent import MultiTurnReactAgent
        import tool_search  # noqa: F401
        import tool_visit  # noqa: F401
        import tool_recall  # noqa: F401
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            f"Missing dependency: {exc.name}. Please ensure requirements.txt is installed."
        ) from exc

    model = os.getenv("DASHSCOPE_MAIN_MODEL", "qwen3-max")
    llm_cfg = {
        "model": model,
        "generate_cfg": {
            "max_input_tokens": 320000,
            "max_retries": 10,
            "temperature": 0.6,
            "top_p": 0.95,
        },
        "model_type": "qwen_dashscope",
    }
    system_message = SYSTEM_PROMPT_MULTI + "\nCurrent date: " + datetime.now().strftime("%Y-%m-%d")
    agent = MultiTurnReactAgent(
        llm=llm_cfg,
        function_list=["search", "visit", "recall"],
        tool_protocol="native",
        system_message=system_message,
    )
    return agent, USER_PROMPT, model


def _run_once(req: InvokeRequest, run_context=None) -> Dict[str, Any]:
    question = req.question.strip()
    if not question:
        raise ValueError("question cannot be empty")

    agent, user_prompt, model = _build_agent()

    task = {
        "item": {"question": question, "answer": ""},
        "rollout_id": 1,
    }

    try:
        result = agent._run(task, model, user_prompt, run_context=run_context)
    except Exception as exc:
        raise RuntimeError(f"agent execution failed: {exc}") from exc

    return {
        "answer": str(result.get("answer", "")).strip(),
        "prediction": str(result.get("prediction", "")).strip(),
        "termination": str(result.get("termination", "")).strip(),
        "raw": result,
    }


def _to_answer_text(result: Dict[str, Any]) -> str:
    if result.get("raw", {}).get("answer_origin") == "executor":
        return "unknown"
    answer = result.get("answer", "") or ""
    prediction = result.get("prediction", "") or ""
    text = answer.strip() if answer.strip() else prediction.strip()
    if result.get("raw", {}).get("final_answer_validation", {}).get("passed"):
        value = json.loads(text)
        return "unknown" if value["abstain"] else value["answer"]
    if not text or text == "No answer found.":
        return "unknown"

    # Ensure pure text answer without markup wrappers.
    text = re.sub(r"</?answer>", "", text, flags=re.IGNORECASE).strip()
    text = re.sub(r"</?think>", "", text, flags=re.IGNORECASE).strip()
    text = " ".join(text.splitlines()).strip()
    normalized = normalize_answer(text)
    return normalized if normalized else "unknown"


def _iter_text_chunks(text: str, chunk_size: int = 24):
    text = text or ""
    if not text:
        yield ""
        return
    for i in range(0, len(text), chunk_size):
        yield text[i : i + chunk_size]


def _evidence_response(raw, run):
    """Expose only this run's executor-rendered quotes, never model-supplied citations."""
    if run["stop_reason"] == "deadline_exceeded":
        raise HTTPException(status_code=504, detail="request timeout")
    response = {"run_id": run["run_id"], "status": run["status"],
                "answer": "unknown", "citations": []}
    validation = raw["final_answer_validation"]
    if run["status"] != "finished" or raw["answer_origin"] != "model":
        reason = "rejected" if validation["status"] == "rejected" else "stopped"
        return {**response, "evidence_status": reason}
    answer = validation.get("materialized_answer")
    if (validation["passed"] is not True or validation.get("run_id") != run["run_id"]
            or not answer):
        return {**response, "evidence_status": "rejected"}
    if answer["abstain"]:
        return {**response, "evidence_status": "abstained"}
    fields = ("evidence_id", "url", "quote", "start", "end", "offset_unit", "snapshot_sha256")
    return {**response, "answer": answer["answer"], "evidence_status": "exact_source_only",
            "citations": [{key: citation[key] for key in fields} for citation in answer["citations"]]}


@app.post("/")
async def query(req: InvokeRequest, request: Request):
    stream = "text/event-stream" in request.headers.get("accept", "").lower()
    if stream and req.include_evidence:
        raise HTTPException(status_code=406, detail="include_evidence requires a JSON response")
    context = RunContext(timeout_seconds=REQUEST_TIMEOUT_SECONDS)
    if not stream:
        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(_run_once, req, context),
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            if req.include_evidence:
                return _evidence_response(result["raw"], context.summary())
            return {
                "answer": _to_answer_text(result),
                "run_id": context.run_id,
                "status": context.summary()["status"],
            }
        except ValueError as exc:
            context.finish("failed")
            detail = "question cannot be empty" if not req.question.strip() else "invalid request"
            raise HTTPException(status_code=400, detail=detail) from exc
        except asyncio.CancelledError:
            context.cancel("client_disconnected")
            raise
        except TimeoutError as exc:
            context.cancel("deadline_exceeded")
            raise HTTPException(status_code=504, detail="request timeout") from exc
        except RuntimeError as exc:
            context.finish("failed")
            raise HTTPException(status_code=500, detail="agent execution failed") from exc

    async def stream_response():
        task = None
        try:
            task = asyncio.create_task(
                asyncio.wait_for(
                    asyncio.to_thread(_run_once, req, context),
                    timeout=REQUEST_TIMEOUT_SECONDS,
                )
            )
            while not task.done():
                yield "event: Ping\n\n"
                await asyncio.sleep(PING_INTERVAL_SECONDS)

            result = await task
            answer_text = _to_answer_text(result)
            for piece in _iter_text_chunks(answer_text):
                yield "event: Message\n"
                yield f"data: {json.dumps({'answer': piece}, ensure_ascii=False)}\n\n"
                await asyncio.sleep(0)
        except TimeoutError:
            context.cancel("deadline_exceeded")
            yield "event: Message\n"
            yield f"data: {json.dumps({'answer': 'unknown'}, ensure_ascii=False)}\n\n"
        except (ValueError, RuntimeError):
            context.cancel("execution_failed")
            yield "event: Message\n"
            yield f"data: {json.dumps({'answer': 'unknown'}, ensure_ascii=False)}\n\n"

        finally:
            if task is not None and not task.done():
                context.cancel("client_disconnected")
                task.cancel()

    return StreamingResponse(stream_response(), media_type="text/event-stream",
                             headers={"X-Run-ID": context.run_id})
