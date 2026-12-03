"""Minimal client for the local OpenAI-compatible engine: streamed chat and schema-constrained JSON."""

from __future__ import annotations

import json
from typing import AsyncIterator

import httpx

TIMEOUT = httpx.Timeout(30.0, read=900.0)

# The model answers directly: no hidden "thinking" pass (much faster on a CPU; models without a
# thinking mode simply ignore this).
NO_THINKING = {"enable_thinking": False}

# Requests currently running against the engine. The engine waits for 0 before it restarts
# (e.g. to switch to an updated model), so no answer is cut off half-way.
ACTIVE = 0


def active() -> int:
    return ACTIVE


class _Track:
    def __enter__(self):
        global ACTIVE
        ACTIVE += 1

    def __exit__(self, *exc):
        global ACTIVE
        ACTIVE -= 1


class LLMError(Exception):
    pass


async def stream_chat(base_url: str, messages: list[dict], temperature: float = 0.3,
                      max_tokens: int = 1200) -> AsyncIterator[str]:
    body = {"model": "local", "messages": messages, "stream": True, "temperature": temperature,
            "max_tokens": max_tokens, "chat_template_kwargs": NO_THINKING}
    try:
        with _Track():
            async with httpx.AsyncClient(timeout=TIMEOUT) as c:
                async with c.stream("POST", f"{base_url}/chat/completions", json=body) as r:
                    if r.status_code != 200:
                        raise LLMError(f"AI engine error {r.status_code}: {(await r.aread())[:300]!r}")
                    async for line in r.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data)
                        except ValueError:
                            continue
                        for ch in chunk.get("choices", []):
                            piece = (ch.get("delta") or {}).get("content")
                            if piece:
                                yield piece
    except httpx.HTTPError as exc:
        raise LLMError(f"The offline AI is not responding ({type(exc).__name__}).") from exc


class IncompleteJSON(LLMError):
    """The model's JSON answer was cut off. `partial` holds whatever could be recovered."""

    def __init__(self, message: str, partial: dict | None, reason: str):
        super().__init__(message)
        self.partial, self.reason = partial, reason


def repair_json(text: str) -> dict | None:
    """Recover the longest valid prefix of a cut-off JSON object by closing open brackets.

    Example: '{"roles":[{"a":1},{"a":2},{"a"' -> {"roles":[{"a":1},{"a":2}]}
    """
    # candidate ends: just after a closing bracket, or just before a comma (end of a finished value)
    cut_points = [i + 1 for i, ch in enumerate(text) if ch in "}]"] + [i for i, ch in enumerate(text) if ch == ","]
    for end in sorted(set(cut_points), reverse=True)[:600]:
        prefix = text[:end]
        stack, in_str, esc = [], False, False
        for ch in prefix:
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch in "{[":
                stack.append(ch)
            elif ch in "}]":
                if stack:
                    stack.pop()
        if in_str:
            continue
        closing = "".join("}" if c == "{" else "]" for c in reversed(stack))
        try:
            obj = json.loads(prefix + closing)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


async def json_completion(base_url: str, system: str, user: str, schema: dict, max_tokens: int = 2048) -> dict:
    body = {"model": "local", "temperature": 0.1, "max_tokens": max_tokens, "stream": False,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_schema", "json_schema": {"name": "result", "schema": schema}},
            "chat_template_kwargs": NO_THINKING}
    try:
        with _Track():
            async with httpx.AsyncClient(timeout=TIMEOUT) as c:
                r = await c.post(f"{base_url}/chat/completions", json=body)
    except httpx.HTTPError as exc:
        raise LLMError(f"The offline AI is not responding ({type(exc).__name__}).") from exc
    if r.status_code != 200:
        raise LLMError(f"AI engine error {r.status_code}: {r.text[:300]}")
    data = r.json()
    choice = data["choices"][0]
    content = choice["message"].get("content") or "{}"
    try:
        return json.loads(content)
    except ValueError:
        pass
    used = (data.get("usage") or {}).get("completion_tokens")
    if choice.get("finish_reason") == "length":
        reason = (f"The AI's answer was longer than its limit ({used or max_tokens} of {max_tokens} tokens) "
                  "and was cut off before it finished.")
    else:
        reason = "The AI stopped in the middle of its answer, so the data was not complete."
    raise IncompleteJSON("The AI returned incomplete data.", repair_json(content), reason)
