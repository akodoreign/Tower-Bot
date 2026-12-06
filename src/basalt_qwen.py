"""Translate Tower's non-streaming Ollama chat contract for the pinned Basalt model."""
from __future__ import annotations

import json as jsonlib
import os
from typing import Any

import httpx

MODEL = "qwen4-35b-a3b"


def base_url() -> str:
    return os.getenv("BASALT_QWEN_URL", "").strip().rstrip("/")


def is_qwen4(model: object) -> bool:
    return model in (MODEL, f"{MODEL}:latest", "qwen4:35b-a3b")


def chat_base(url: str, payload: Any) -> str:
    base = base_url()
    if (not base or not isinstance(payload, dict) or "messages" not in payload
            or "format" in payload or payload.get("stream") or not is_qwen4(payload.get("model"))):
        return ""
    try:
        target = httpx.URL(url)
        ollama = httpx.URL(os.getenv("OLLAMA_URL", "http://localhost:11434/api/chat"))
    except httpx.InvalidURL:
        return ""
    if (target.is_absolute_url and target.scheme in ("http", "https")
            and target.scheme == ollama.scheme and target.netloc == ollama.netloc
            and target.path == "/api/chat"):
        return base
    return ""


def _basalt_client(timeout: Any) -> httpx.AsyncClient:
    # Basalt is a separate origin. Inherit the deadline, not the caller's session.
    return httpx.AsyncClient(timeout=timeout, trust_env=False)


async def health(client: httpx.AsyncClient, base: str) -> dict:
    async with _basalt_client(client.timeout) as basalt:
        response = await basalt.get(f"{base}/health")
    data = response.raise_for_status().json()
    if (not isinstance(data, dict) or data.get("status") != "ok"
            or data.get("service") != "basalt" or data.get("model") != MODEL
            or not isinstance(data.get("loaded"), bool)):
        raise ValueError("unexpected Basalt Qwen health response")
    return data


async def unload(client: httpx.AsyncClient, base: str) -> None:
    async with _basalt_client(client.timeout) as basalt:
        response = await basalt.post(f"{base}/v1/unload", json={"model": MODEL})
    data = response.raise_for_status().json()
    if (not isinstance(data, dict) or data.get("status") not in ("unloaded", "not loaded")
            or data.get("loaded") is not False or data.get("loading", False) is not False):
        raise ValueError("Basalt did not confirm the model was unloaded")


_OPTIONS = {
    "num_predict": "max_tokens", "repeat_penalty": "repetition_penalty",
    "repeat_last_n": "penalty_last_n", **{name: name for name in (
        "temperature", "top_p", "top_k", "min_p", "seed", "stop",
        "presence_penalty", "frequency_penalty",
    )},
}


def _image_url(encoded: str) -> str:
    if encoded.startswith("data:image/"):
        return encoded
    # Basalt decodes the bytes; supply a meaningful MIME type for common inputs.
    kind = next((kind for prefix, kind in (("/9j/", "jpeg"), ("R0lGOD", "gif"),
                                          ("UklGR", "webp")) if encoded.startswith(prefix)), "png")
    return f"data:image/{kind};base64,{encoded}"


def _message(message: dict) -> dict:
    result = dict(message)
    if thinking := result.pop("thinking", None):
        result["reasoning_content"] = thinking
    if images := result.pop("images", None):
        text = result.get("content")
        parts = [{"type": "text", "text": text}] if text else []
        parts.extend({"type": "image_url", "image_url": {"url": _image_url(image)}} for image in images)
        result["content"] = parts
    return result


async def post_chat(client: httpx.AsyncClient, base: str, *, json: dict, **kwargs: Any) -> httpx.Response:
    body = {"model": MODEL, "stream": False, "messages": [_message(m) for m in json["messages"]]}
    body["reasoning_effort"] = "medium" if json["think"] is True else json["think"] or "none"
    if "tools" in json:
        body["tools"] = json["tools"]
    # Basalt's model owns its context and GPU placement; num_ctx/num_gpu are
    # Ollama runner options, not request-level overrides on this backend.
    options = json.get("options") or {}
    body.update({target: options[source] for source, target in _OPTIONS.items() if source in options})
    async with _basalt_client(kwargs.get("timeout", client.timeout)) as basalt:
        response = await basalt.post(f"{base}/v1/chat/completions", json=body)
    if not response.is_success:
        return response

    data = response.json()
    choice = data["choices"][0]
    assistant = choice["message"]
    message: dict[str, Any] = {"role": "assistant", "content": assistant.get("content") or ""}
    if thinking := assistant.get("reasoning_content"):
        message["thinking"] = thinking
    if calls := assistant.get("tool_calls"):
        message["tool_calls"] = []
        for call in calls:
            function = dict(call["function"])
            if isinstance(args := function.get("arguments"), str):
                function["arguments"] = jsonlib.loads(args) if args.strip() else {}
            message["tool_calls"].append({**call, "function": function})
    finish = choice.get("finish_reason")
    usage = data.get("usage") or {}
    return httpx.Response(response.status_code, request=response.request, extensions=response.extensions, json={
        "model": json["model"], "message": message,
        "done": True, "done_reason": "stop" if finish == "tool_calls" else finish,
        "prompt_eval_count": usage.get("prompt_tokens", 0), "eval_count": usage.get("completion_tokens", 0),
    })
