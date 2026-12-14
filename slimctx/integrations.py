"""Compress automatically inside the official Anthropic and OpenAI Python SDKs.

    from anthropic import Anthropic
    from slimctx.integrations import wrap_anthropic

    client = wrap_anthropic(Anthropic())
    client.messages.create(model=..., messages=messages)   # tool output is compressed first

Works with sync and async clients. Without wrapping, you can also call
`slimctx.compress(messages)` yourself, or point the SDK's base_url at the proxy.
"""

from __future__ import annotations

import functools
import inspect
from typing import Any

from slimctx.pipeline import Settings, compress, compress_input


def _patch(resource: Any, method: str, key: str, fn, settings: Settings | None) -> None:
    original = getattr(resource, method, None)
    if original is None or getattr(original, "__slimctx__", False):
        return

    def transform(kwargs: dict) -> dict:
        value = kwargs.get(key)
        if isinstance(value, list):
            kwargs = dict(kwargs)
            kwargs[key] = fn(value, settings=settings).messages
        return kwargs

    if inspect.iscoroutinefunction(original):

        @functools.wraps(original)
        async def wrapper(*args, **kwargs):
            return await original(*args, **transform(kwargs))
    else:

        @functools.wraps(original)
        def wrapper(*args, **kwargs):
            return original(*args, **transform(kwargs))

    wrapper.__slimctx__ = True
    setattr(resource, method, wrapper)


def wrap_anthropic(client, settings: Settings | None = None):
    """Compress `messages` before every `client.messages.create` / `.stream` call."""
    _patch(client.messages, "create", "messages", compress, settings)
    _patch(client.messages, "stream", "messages", compress, settings)
    return client


def wrap_openai(client, settings: Settings | None = None):
    """Compress before `chat.completions.create` and `responses.create` calls."""
    _patch(client.chat.completions, "create", "messages", compress, settings)
    if hasattr(client, "responses"):
        _patch(client.responses, "create", "input", compress_input, settings)
    return client
