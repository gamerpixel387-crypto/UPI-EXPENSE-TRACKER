"""Local models through Ollama, as a drop-in for the Claude client in assistant.py.

For development: free, no key, and the user's figures stay on this machine. One
PC answers one question at a time, so a public deployment should use a hosted
model (ASSISTANT_PROVIDER=claude).

``create`` takes the Messages-API style conversation that assistant.py builds and
returns an object with the same ``stop_reason`` and ``content`` blocks, so the tool
loop, the number check and the template fallback are shared by both providers.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

import httpx

log = logging.getLogger(__name__)

KEEP_ALIVE = "30m"  # loading the model takes about a minute; keep it ready between questions
NUM_CTX = 8192


class OllamaUnavailable(RuntimeError):
    """Ollama is not running, the model is missing, or it crashed."""


@dataclass
class Block:
    type: str
    text: str = ""
    id: str = ""
    name: str = ""
    input: dict[str, Any] = field(default_factory=dict)


@dataclass
class Response:
    content: list[Block]
    stop_reason: str


def _to_ollama(system: str, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [{"role": "system", "content": system}]
    tool_names: dict[str, str] = {}
    for m in messages:
        content = m["content"]
        if isinstance(content, str):
            out.append({"role": m["role"], "content": content})
        elif m["role"] == "assistant":
            calls = [b for b in content if b.type == "tool_use"]
            tool_names.update({b.id: b.name for b in calls})
            out.append({
                "role": "assistant",
                "content": " ".join(b.text for b in content if b.type == "text"),
                **({"tool_calls": [{"function": {"name": b.name, "arguments": b.input}}
                                   for b in calls]} if calls else {}),
            })
        else:  # tool results
            out.extend({"role": "tool", "tool_name": tool_names.get(r["tool_use_id"], ""),
                        "content": r["content"]} for r in content)
    return out


class OllamaClient:
    def __init__(self, base_url: str, model: str, client: httpx.Client | None = None) -> None:
        self._model = model
        # Generous read timeout: the first question may have to load the model.
        self._http = client or httpx.Client(base_url=base_url.rstrip("/"),
                                            timeout=httpx.Timeout(150, connect=3))

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        try:
            r = self._http.post(path, json={"model": self._model, "stream": False,
                                            "keep_alive": KEEP_ALIVE, **body})
            r.raise_for_status()
            return r.json()
        except httpx.HTTPStatusError as exc:
            log.error("ollama %s for model %s: %s", exc.response.status_code, self._model,
                      exc.response.text[:300])
            raise OllamaUnavailable from exc
        except (httpx.HTTPError, ValueError) as exc:
            log.error("ollama unreachable: %r", exc)
            raise OllamaUnavailable from exc

    def warm_up(self) -> None:
        """Load the model. The context size must match ``create`` or Ollama loads it again."""
        try:
            self._post("/api/generate", {"options": {"num_ctx": NUM_CTX}})
            log.info("ollama model %s is ready", self._model)
        except OllamaUnavailable:
            pass  # already logged; questions report it to the user

    def create(self, system: str, tools: list[dict[str, Any]],
               messages: list[dict[str, Any]]) -> Response:
        data = self._post("/api/chat", {
            "think": False,
            "options": {"temperature": 0, "num_ctx": NUM_CTX},
            "tools": [{"type": "function", "function": {
                "name": t["name"], "description": t["description"],
                "parameters": t["input_schema"]}} for t in tools],
            "messages": _to_ollama(system, messages),
        })
        msg = data.get("message") or {}
        blocks = [Block("text", text=msg["content"])] if msg.get("content") else []
        calls = msg.get("tool_calls") or []
        # Ids only need to be unique within one conversation.
        blocks += [Block("tool_use", id=f"call_{len(messages)}_{i}", name=c["function"]["name"],
                         input=c["function"].get("arguments") or {}) for i, c in enumerate(calls)]
        if calls:
            return Response(blocks, "tool_use")
        return Response(blocks, "max_tokens" if data.get("done_reason") == "length" else "end_turn")
