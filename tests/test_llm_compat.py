"""Behaviour needed by local servers (Ollama, llama.cpp, LM Studio) that differ from vLLM in small ways."""
import json

import anyio
import httpx

from back.llm import LLMClient, normalize_base_url, normalize_message

KNOWN = {"get_asset_status"}


def test_base_url_accepts_v1_suffix():
    assert normalize_base_url("http://localhost:11434/v1/") == "http://localhost:11434"
    assert normalize_base_url("http://vllm:8001") == "http://vllm:8001"


def test_think_block_is_removed():
    assert normalize_message({"content": "<think>hmm</think>\n\nBonjour"}, KNOWN)["content"] == "Bonjour"
    # template already opened <think>: only the closing tag is in the output
    assert normalize_message({"content": "hmm...</think>Bonjour"}, KNOWN)["content"] == "Bonjour"


def test_native_tool_call_gets_id_and_string_arguments():
    msg = normalize_message({"content": "", "tool_calls": [{"function": {"name": "get_asset_status", "arguments": {"asset_id": "A-001"}}}]}, KNOWN)
    call = msg["tool_calls"][0]
    assert call["id"] and call["type"] == "function"
    assert json.loads(call["function"]["arguments"]) == {"asset_id": "A-001"}


def test_tool_call_written_as_text_is_recovered():
    for text in (
        '<tool_call>\n{"name": "get_asset_status", "arguments": {"asset_id": "A-002"}}\n</tool_call>',
        '```json\n{"name": "get_asset_status", "parameters": {"asset_id": "A-002"}}\n```',
        '<think>x</think>{"name": "get_asset_status", "arguments": {"asset_id": "A-002"}}',
    ):
        msg = normalize_message({"content": text}, KNOWN)
        assert msg["content"] is None, text
        assert json.loads(msg["tool_calls"][0]["function"]["arguments"]) == {"asset_id": "A-002"}


def test_text_naming_unknown_tool_stays_text():
    text = '{"name": "rm_rf", "arguments": {}}'
    assert normalize_message({"content": text}, KNOWN) == {"role": "assistant", "content": text}


def test_auto_model_and_extra_body():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "qwen3:8b"}]})
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "ok"}}]})

    client = LLMClient("http://ollama:11434/v1", "auto", 5, transport=httpx.MockTransport(handler),
                       extra_body={"chat_template_kwargs": {"enable_thinking": False}})
    reply = anyio.run(client.chat, [{"role": "user", "content": "hi"}])
    assert reply["choices"][0]["message"]["content"] == "ok"
    body = json.loads(seen[-1].content)
    assert body["model"] == "qwen3:8b" and body["chat_template_kwargs"] == {"enable_thinking": False}
    assert seen[-1].url.path == "/v1/chat/completions"
    assert "authorization" not in seen[-1].headers
    assert client.current_model == "qwen3:8b"
