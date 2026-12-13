"""One SDK request per ledger entry, with its decoded response retained."""
import json
import os
from uuid import uuid4

from model_errors import ModelResponseProtocolError, ProviderError, identifier
from run_context import Completion, current_run


def provider_usage(response):
    usage = getattr(response, "usage", None)
    total = getattr(usage, "total_tokens", None)
    prompt = getattr(usage, "prompt_tokens", None)
    completion = getattr(usage, "completion_tokens", None)
    if total is None and isinstance(prompt, int) and isinstance(completion, int):
        total = prompt + completion
    if not isinstance(total, int):
        return None
    return {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": total}


def _decoded(value):
    """SDK models retain their full body; small test doubles use public fields."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {key: _decoded(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_decoded(item) for item in value]
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return {key: _decoded(item) for key, item in vars(value).items() if not key.startswith("_")}


def _metadata(response, response_path, finish_reason=None):
    return {"id": getattr(response, "id", None),
            "response_model": getattr(response, "model", None),
            "finish_reason": finish_reason,
            "request_id": identifier(getattr(response, "_request_id", None)),
            "response_path": str(response_path.resolve()) if response_path else None}


def estimate_input_units(messages, tools=None, tool_choice=None, parallel_tool_calls=None):
    """The same conservative input reservation used at real request admission."""
    structured = tools is not None or any(m.get("role") == "tool" or "tool_calls" in m
                                         or not isinstance(m.get("content"), str) for m in messages)
    if structured:
        payload = {"messages": messages, "tools": tools, "tool_choice": tool_choice,
                   "parallel_tool_calls": parallel_tool_calls}
        return len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) + 32 * len(messages)
    return sum(len(m["content"].encode("utf-8")) for m in messages) + 32 * len(messages)


def complete(messages, model, *, purpose, client_factory, max_output_tokens=4096,
             temperature=0.6, top_p=None, stop=None, extra=None, stream=False,
             return_completion=False, tools=None, tool_choice=None,
             parallel_tool_calls=None):
    if stream and tools is not None:
        raise ValueError("native_tool_calls_require_non_streaming")
    context = current_run()
    response_path = context.directory / "model_responses" / f"{uuid4().hex}.json" if context else None
    record = {"schema_version": 1, "kind": "sdk_decoded_response_not_http_bytes",
              "purpose": purpose, "requested_model": model, "status": "in_flight",
              "request": None, "response": None, "chunks": [], "metadata": None, "error": None}

    def save():
        if response_path:
            response_path.parent.mkdir(exist_ok=True)
            temporary = response_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(response_path)

    def request():
        timeout = context.remaining_seconds(120) if context else 120
        kwargs = dict(model=model, messages=messages, temperature=temperature,
                      max_tokens=max_output_tokens, timeout=timeout, extra_body=extra or {})
        if top_p is not None:
            kwargs["top_p"] = top_p
        if stop is not None:
            kwargs["stop"] = stop
        if tools is not None:
            kwargs["tools"] = tools
        if tool_choice is not None:
            kwargs["tool_choice"] = tool_choice
        if parallel_tool_calls is not None:
            kwargs["parallel_tool_calls"] = parallel_tool_calls
        if stream:
            kwargs.update(stream=True, stream_options={"include_usage": True})
        # Model request data only: client credentials and HTTP headers never enter
        # this structure. Error records below contain no response body.
        record["request"] = _decoded(kwargs)
        save()
        try:
            with client_factory(api_key=os.getenv("DASHSCOPE_API_KEY", "EMPTY"),
                                base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
                                max_retries=0) as client:
                response = client.chat.completions.create(**kwargs)
                if not stream:
                    record["response"] = _decoded(response)
                    record["metadata"] = _metadata(response, response_path)
                    save()
                    choices = getattr(response, "choices", None)
                    if not choices or getattr(choices[0], "message", None) is None:
                        reason = "missing_response_message" if choices else "missing_response_choices"
                        raise ModelResponseProtocolError(reason, usage=provider_usage(response),
                                                         metadata=record["metadata"])
                    choice = choices[0]
                    message = _decoded(choice.message)
                    metadata = _metadata(response, response_path, getattr(choice, "finish_reason", None))
                    record.update(status="received", metadata=metadata)
                    save()
                    return Completion(choice.message.content or "", provider_usage(response), message, metadata)
                text, reasoning, usage = [], [], None
                metadata = _metadata(response, response_path)
                try:
                    for chunk in response:
                        record["chunks"].append(_decoded(chunk))
                        metadata["id"] = getattr(chunk, "id", None) or metadata["id"]
                        metadata["response_model"] = getattr(chunk, "model", None) or metadata["response_model"]
                        metadata["request_id"] = identifier(getattr(chunk, "_request_id", None)) or metadata["request_id"]
                        if chunk.choices:
                            finish = getattr(chunk.choices[0], "finish_reason", None)
                            if finish is not None:
                                metadata["finish_reason"] = finish
                        record["metadata"] = metadata
                        save()
                        if context:
                            context.check()
                        if provider_usage(chunk) is not None:
                            usage = provider_usage(chunk)
                        if chunk.choices:
                            delta = chunk.choices[0].delta
                            if getattr(delta, "tool_calls", None):
                                raise ValueError("native_tool_calls_require_non_streaming")
                            text.append(delta.content or "")
                            reasoning.append(getattr(delta, "reasoning_content", None) or "")
                finally:
                    response.close()
                message = {"role": "assistant", "content": "".join(text)}
                if any(reasoning):
                    message["reasoning_content"] = "".join(reasoning)
                record.update(status="received", metadata=metadata, assembled_message=message)
                save()
                content = message["content"]
                for marker in stop or []:
                    content = content.split(marker, 1)[0]
                if any(reasoning):
                    content = "<think>" + "".join(reasoning) + "</think>\n" + content
                return Completion(content, usage, message, metadata)
        except BaseException as error:
            # Persist partial SDK evidence, then propagate. Never serialize error
            # bodies, exception text, HTTP headers or request credentials.
            if isinstance(error, ProviderError):
                details = error.details
            elif isinstance(error, ModelResponseProtocolError):
                details = {"type": type(error).__name__, "category": error.category,
                           "status_code": None, "request_id": (error.metadata or {}).get("request_id")}
            else:
                details = {"type": type(error).__name__, "status_code": getattr(error, "status_code", None),
                           "request_id": identifier(getattr(error, "request_id", None))}
            record.update(status="failed", error=details)
            save()
            raise

    if context is None:
        reply = request()
        return reply if return_completion else reply.content
    # Preserve legacy text estimates for archived reader comparisons. Structured
    # calls include tool definitions, call IDs and arguments, not just content.
    input_estimate = estimate_input_units(messages, tools, tool_choice, parallel_tool_calls)
    output_reservation = max_output_tokens + (extra or {}).get("thinking_budget", 0)
    reply = context.external_call(purpose, request, model=model,
                                  input_estimate=input_estimate,
                                  output_reservation=output_reservation,
                                  response_path=str(response_path.resolve()))
    return reply if return_completion else reply.content
