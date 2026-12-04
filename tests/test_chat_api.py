import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from types import SimpleNamespace

import pytest

from consumer.chat_api import ChatAPIConsumer, ChatAPIError
from consumer.llm_consumer import LLMConsumer


class Response:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status_code = status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def iter_content(self, size):
        yield json.dumps(self.payload).encode()


def test_chat_api_keeps_original_user_message(monkeypatch):
    def post(endpoint, **options):
        assert endpoint == "http://localhost:11434/v1/chat/completions"
        assert not options["allow_redirects"]
        assert "tools" not in options["json"]
        messages = options["json"]["messages"]
        assert json.loads(messages[1]["content"]) == {"evidence": "Evidence \n with symbols: ₹."}
        assert messages[2] == {"role": "user", "content": "  What changed?\n"}
        return Response({"choices": [{"message": {"content": "Revenue rose."}}]})

    monkeypatch.setattr("consumer.chat_api.requests.post", post)
    client = ChatAPIConsumer("http://localhost:11434/v1/", "local-model")
    assert client.answer("  What changed?\n", "Evidence \n with symbols: ₹.", {}) == "Revenue rose."


def test_api_error_surfaces_status_without_response_body(monkeypatch):
    monkeypatch.setattr("consumer.chat_api.requests.post", lambda *args, **kwargs: Response({}, 429))
    client = ChatAPIConsumer("https://api.example.com/v1", "model", "key")
    with pytest.raises(ChatAPIError, match="HTTP 429"):
        client.answer("Question", "Evidence", {})


def test_api_key_requires_encrypted_remote_connection():
    with pytest.raises(ValueError, match="HTTPS"):
        ChatAPIConsumer("http://api.example.com/v1", "model", "key")


def test_anthropic_preserves_original_text_block(monkeypatch):
    def create(**options):
        blocks = options["messages"][0]["content"]
        assert json.loads(blocks[0]["text"]) == {"evidence": "Evidence"}
        assert blocks[1]["text"] == "  Question?\n"
        return SimpleNamespace(content=[SimpleNamespace(type="text", text="Answer.")])

    client = SimpleNamespace(messages=SimpleNamespace(create=create))
    monkeypatch.setitem(sys.modules, "anthropic", SimpleNamespace(Anthropic=lambda: client))
    assert LLMConsumer().answer("  Question?\n", "Evidence", {}) == "Answer."


def test_chat_api_makes_real_http_request_to_local_endpoint(monkeypatch):
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append((self.path, payload))
            body = b'{"choices":[{"message":{"content":"Answer from localhost."}}]}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = ChatAPIConsumer(f"http://127.0.0.1:{server.server_port}/v1", "fixture")
            assert client.answer("  What was the amount?\n", "Revenue was ₹2 crore.", {}) == "Answer from localhost."
        finally:
            server.shutdown()
            thread.join()

    path, payload = received[0]
    assert path == "/v1/chat/completions"
    assert payload["messages"][-1]["content"] == "  What was the amount?\n"
    assert json.loads(payload["messages"][-2]["content"]) == {"evidence": "Revenue was ₹2 crore."}
