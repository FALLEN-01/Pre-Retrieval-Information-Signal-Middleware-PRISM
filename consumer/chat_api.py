"""Chat Completions adapter for local and hosted compatible endpoints."""

import json
from urllib.parse import urlsplit

import requests

from .context import SYSTEM_PROMPT, evidence_message


class ChatAPIError(RuntimeError):
    """The configured model endpoint could not provide an answer."""


class ChatAPIConsumer:
    def __init__(self, base_url: str, model: str, api_key: str | None = None):
        base = urlsplit(base_url)
        if (base.scheme not in {"http", "https"} or not base.hostname or base.username is not None
                or base.query or base.fragment or not model.strip()):
            raise ValueError("supply an HTTP(S) API base URL and a model name")
        if api_key and base.scheme == "http" and base.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("use HTTPS when sending an API key to a remote model")
        self.endpoint = base_url.rstrip("/") + "/chat/completions"
        self.model = model
        self.headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

    def answer(self, query: str, optimized_context: str, metadata: dict) -> str:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": evidence_message(optimized_context)},
                {"role": "user", "content": query},
            ],
        }
        try:
            with requests.post(
                self.endpoint, json=payload, headers=self.headers,
                timeout=(5, 60), allow_redirects=False, stream=True,
            ) as response:
                if response.status_code != 200:
                    raise ChatAPIError(f"Model endpoint returned HTTP {response.status_code}.")
                data = bytearray()
                for block in response.iter_content(16384):
                    data.extend(block)
                    if len(data) > 1024 * 1024:
                        raise ChatAPIError("Model response exceeded 1 MiB.")
        except requests.RequestException as exc:
            raise ChatAPIError("Could not complete the model API request.") from exc
        try:
            answer = json.loads(data)["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ChatAPIError("Model endpoint returned an invalid chat response.") from exc
        if not isinstance(answer, str) or not answer.strip():
            raise ChatAPIError("Model endpoint returned no answer text.")
        return answer
