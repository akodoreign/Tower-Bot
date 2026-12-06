"""Exercise the real queue and adapter over in-memory HTTP; never call a service."""
import json
from functools import partial

import httpx
import pytest

from src import basalt_qwen, gpu_queue, ollama_busy, resource_cop

OLLAMA = "http://ollama.test/api/chat"
BASALT = "http://basalt.test"
MODEL = "qwen4-35b-a3b"


@pytest.fixture
def use_http(monkeypatch, isolated_gpu_queue, fake_db):
    monkeypatch.setenv("OLLAMA_URL", OLLAMA)
    monkeypatch.setenv("BASALT_QWEN_URL", BASALT + "/")
    monkeypatch.setattr(ollama_busy, "_db_cache_ts", 0.0)
    client = httpx.AsyncClient

    def install(handler):
        factory = partial(client, transport=httpx.MockTransport(handler))
        monkeypatch.setattr(httpx, "AsyncClient", factory)
        return factory

    return install


@pytest.mark.parametrize("url, expected", [
    ("http://OLLAMA.test:80/api/chat", BASALT),
    ("http://alternate.test/api/chat", ""),
    ("https://ollama.test/api/chat", ""),
    ("http://ollama.test:11434/api/chat", ""),
    ("/api/chat", ""),
    ("http://ollama.test/api/generate", ""),
])
def test_chat_route_requires_configured_origin_and_path(use_http, url, expected):
    assert basalt_qwen.chat_base(url, {"model": MODEL, "messages": []}) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("output_format", ["json", {"type": "object", "properties": {}}])
async def test_formatted_chat_stays_on_native_ollama(use_http, output_format):
    def reply(req):
        assert str(req.url) == OLLAMA
        assert json.loads(req.content)["format"] == output_format
        return httpx.Response(200, json={"message": {"content": "{}"}})

    async with use_http(reply)() as client:
        response = await gpu_queue.text_post(client, OLLAMA, json={
            "model": MODEL, "messages": [], "stream": False, "format": output_format,
        })
    assert response.json()["message"]["content"] == "{}"


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["chat", "chat-with-overrides", "health", "unload"])
async def test_basalt_transport_uses_only_its_own_request_state(use_http, operation):
    def mark_auth(req):
        req.headers["X-Fixture-Auth"] = "on"
        return req

    caller_timeout = httpx.Timeout(31, connect=2)
    override_timeout = httpx.Timeout(17, connect=1)
    overridden = operation == "chat-with-overrides"

    def reply(req):
        assert req.url.host == "basalt.test"
        assert not ({"cookie", "x-client-label", "x-request-label", "x-fixture-auth"} & req.headers.keys())
        assert not req.url.query
        assert req.extensions["timeout"] == (override_timeout if overridden else caller_timeout).as_dict()
        if operation == "health":
            return httpx.Response(200, json={"status": "ok", "service": "basalt", "model": MODEL, "loaded": True})
        if operation == "unload":
            return httpx.Response(200, json={"status": "unloaded", "loaded": False})
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    async with use_http(reply)(timeout=caller_timeout, headers={"X-Client-Label": "caller"},
                               cookies={"fixture": "on"}, params={"label": "caller"}, auth=mark_auth) as client:
        if operation == "health":
            await basalt_qwen.health(client, BASALT)
        elif operation == "unload":
            await basalt_qwen.unload(client, BASALT)
        else:
            kwargs = {"timeout": override_timeout, "auth": mark_auth, "headers": {"X-Request-Label": "caller"},
                      "cookies": {"request_fixture": "on"}, "params": {"label": "request"}} if overridden else {}
            await gpu_queue.text_post(client, OLLAMA, json={"model": MODEL, "messages": []}, **kwargs)


@pytest.mark.asyncio
async def test_text_post_translates_native_vision_chat(use_http):
    payload = {
        "model": MODEL, "stream": False,
        "messages": [{"role": "user", "content": "Color?", "images": ["iVBORw0KGgo="]}],
        "options": {"think": False, "num_predict": 27, "temperature": 0.3, "top_k": 12,
                    "top_p": 0.8, "repeat_penalty": 1.2, "stop": ["END"], "num_ctx": 8192,
                    "num_gpu": 99},
    }

    def reply(req):
        assert gpu_queue.holds_turn()
        assert str(req.url) == BASALT + "/v1/chat/completions"
        assert json.loads(req.content) == {
            "model": MODEL, "stream": False, "reasoning_effort": "none", "max_tokens": 27,
            "temperature": 0.3, "top_k": 12, "top_p": 0.8, "repetition_penalty": 1.2, "stop": ["END"],
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": "Color?"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}},
            ]}],
        }
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": "Red"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 18, "completion_tokens": 2},
        })

    async with use_http(reply)() as client:
        response = await gpu_queue.text_post(client, OLLAMA, json=payload)
    assert isinstance(response, httpx.Response)
    assert response.raise_for_status().json() == {
        "model": MODEL, "message": {"role": "assistant", "content": "Red"}, "done": True,
        "done_reason": "stop", "prompt_eval_count": 18, "eval_count": 2,
    }
    assert payload["options"]["think"] is False


@pytest.mark.asyncio
async def test_text_post_keeps_native_tool_call_arguments_and_thinking(use_http, monkeypatch):
    monkeypatch.setenv("OLLAMA_THINK_TOKENS", "500")
    tools = [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}]

    def reply(req):
        data = json.loads(req.content)
        assert data["tools"] == tools
        assert data["reasoning_effort"] == "medium"
        assert data["max_tokens"] == 540
        return httpx.Response(200, json={"choices": [{"finish_reason": "tool_calls", "message": {
            "content": None, "reasoning_content": "look it up", "tool_calls": [
                {"id": "call_1", "type": "function", "function": {"name": "lookup", "arguments": '{"x":1}'}},
            ],
        }}]})

    async with use_http(reply)() as client:
        response = await gpu_queue.text_post(client, OLLAMA, json={
            "model": MODEL, "messages": [{"role": "user", "content": "Lookup"}], "tools": tools,
            "stream": False, "think": True, "options": {"num_predict": 40},
        })
    message = response.json()["message"]
    assert message["content"] == ""
    assert message["thinking"] == "look it up"
    assert message["tool_calls"][0]["function"]["arguments"] == {"x": 1}
    assert response.json()["done_reason"] == "stop"


@pytest.mark.asyncio
async def test_text_post_preserves_basalt_http_failure_without_ollama_fallback(use_http):
    requests = []

    def reply(req):
        requests.append(str(req.url))
        return httpx.Response(503, json={"error": {"message": "backend busy"}})

    async with use_http(reply)() as client:
        response = await gpu_queue.text_post(client, OLLAMA, json={"model": MODEL, "messages": [], "stream": False})
    assert requests == [BASALT + "/v1/chat/completions"]
    with pytest.raises(httpx.HTTPStatusError):
        response.raise_for_status()
    assert response.json()["error"]["message"] == "backend busy"


@pytest.mark.asyncio
@pytest.mark.parametrize("configured, model", [(True, MODEL), (False, MODEL), (True, "qwen3.6:35b-a3b")])
async def test_probe_and_text_post_use_same_backend(use_http, monkeypatch, configured, model):
    monkeypatch.setenv("OLLAMA_MODEL", model)
    monkeypatch.setenv("OLLAMA_FAST_MODEL", "qwen3.6:35b-a3b")
    if not configured:
        monkeypatch.delenv("BASALT_QWEN_URL")
    routed = configured and model == MODEL
    requests = []

    def reply(req):
        requests.append((req.method, str(req.url)))
        if req.method == "GET":
            if req.url.host == "basalt.test":
                return httpx.Response(200, json={"service": "basalt", "status": "ok", "model": MODEL,
                                                 "loaded": False, "loading": False})
            return httpx.Response(200, json={"models": []})
        if req.url.host == "ollama.test":
            assert json.loads(req.content)["options"] == {"num_ctx": 12345, "num_gpu": 19}
            return httpx.Response(200, json={"message": {"content": "Ollama reply"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "Basalt reply"}}]})

    factory = use_http(reply)

    decision = await resource_cop.ask_ollama("fixture")
    assert decision.run_now  # An unloaded model can be loaded on demand.
    assert decision.details["loaded_models"] == 0
    assert (await resource_cop.ask_ollama("fixture", track="quick")).run_now
    async with factory() as client:
        response = await gpu_queue.text_post(client, OLLAMA, json={
            "model": model, "messages": [{"role": "user", "content": "Hi"}], "stream": False,
            "options": {"num_ctx": 12345, "num_gpu": 19},
        })
    assert requests == [
        ("GET", BASALT + "/health" if routed else "http://ollama.test/api/ps"),
        ("GET", "http://ollama.test/api/ps"),
        ("POST", BASALT + "/v1/chat/completions" if routed else OLLAMA),
    ]
    assert response.json()["message"]["content"] == ("Basalt reply" if routed else "Ollama reply")


@pytest.mark.asyncio
async def test_basalt_health_failure_does_not_probe_ollama(use_http, monkeypatch):
    monkeypatch.setenv("OLLAMA_MODEL", MODEL)
    requests = []

    def reply(req):
        requests.append(str(req.url))
        return httpx.Response(503)

    use_http(reply)
    decision = await resource_cop.ask_ollama("fixture")
    assert not decision.run_now
    assert requests == [BASALT + "/health"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status, body", [
    (409, {"error": {"message": "a request is running or queued"}}),
    (200, {"status": "unloaded", "loaded": True}),
    (200, {"status": "unloaded"}),
    (None, None),
])
async def test_image_turn_fails_closed_even_after_previous_image(use_http, status, body):
    attempts = []

    def reply(req):
        assert str(req.url) == BASALT + "/v1/unload"
        assert req.method == "POST" and json.loads(req.content) == {"model": MODEL}
        attempts.append(req)
        if len(attempts) == 1:
            return httpx.Response(200, json={"status": "unloaded", "loaded": False})
        if status is None:
            raise httpx.ConnectError("fixture connection refused", request=req)
        return httpx.Response(status, json=body)

    use_http(reply)
    async with gpu_queue.turn("image", "first image"):
        pass
    with pytest.raises(gpu_queue.GpuBusyError, match="Basalt"):
        async with gpu_queue.turn("image", "second image"):
            pytest.fail("image work started without a confirmed Basalt unload")
    assert len(attempts) == 2
    assert not gpu_queue.locked()


@pytest.mark.asyncio
async def test_image_turn_does_not_contact_basalt_when_unset(use_http, monkeypatch):
    monkeypatch.delenv("BASALT_QWEN_URL")

    def unexpected(req):
        pytest.fail(f"unexpected HTTP: {req.url}")

    use_http(unexpected)
    async with gpu_queue.turn("image", "legacy image"):
        assert gpu_queue.holds_turn()
