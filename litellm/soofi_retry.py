"""LiteLLM callback `soofi_retry`: ask again when Soofi-S answers with nothing.

Soofi-S sometimes ends a turn with reasoning only: no content, no tool call.
Most often it wrote only the END of a tool call into its reasoning
("...\\n\\nls -la lib/\\n</parameter></function></tool_call>", the start left
out) or announced a step and stopped. A harness takes the empty reply as the
end of the session (OpenClaw retries once and only before any tool ran, Pi
not at all). Sampled again at the same point, the model usually answers
properly. vLLM's parser can convert the cases where a shell
command stands there (SOOFI_MAP_REASONING); this retry covers the rest,
for every client of the gateway.

Applies only to requests that offer tools (agents); Open WebUI's plain
chats through "Soofi-S (vLLM)" are not touched.

A reply counts as empty when, for a request that offers tools, it carries no
tool call and no content other than blank space, and did not stop at the
token limit (finish_reason "length": asking again would hit it again). It is
then requested again, unchanged, up to MAX_RETRIES times; the last attempt is
passed on as it is.

Streaming: chunks with reasoning only go out at once (a long reasoning phase
keeps the connection busy, clients' idle timeouts stay quiet). Everything
else (blank content, finish_reason, usage) is held until the reply turns out
to have content or a tool call: then it is released and the rest streams
through. If the stream ends without, the held chunks are dropped and the
retry's chunks follow in the same response; the client sees the reasoning of
both attempts, then one answer.

Environment (litellm service, docker/serving.yml):
  SOOFI_RETRY_EMPTY        retries per request, default 2; 0 turns it off
  SOOFI_RETRY_EMPTY_MODELS comma-separated model groups it applies to,
                           default "Soofi-S (Agent Backend)" and "Soofi-S
                           (vLLM)" (not the raw and noretry names: A/B
                           runs need those untouched)
Each retry is logged as "soofi_retry: empty reply ...".
"""
from __future__ import annotations

import logging
import os

from litellm.integrations.custom_logger import CustomLogger

log = logging.getLogger("soofi_retry")
if not log.handlers:
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(_h)
    log.setLevel(logging.INFO)
    log.propagate = False

MAX_RETRIES = int(os.environ.get("SOOFI_RETRY_EMPTY", "2") or 0)
MODELS = frozenset(m.strip() for m in os.environ.get(
    "SOOFI_RETRY_EMPTY_MODELS", "Soofi-S (Agent Backend),Soofi-S (vLLM)").split(",") if m.strip())

# OpenAI chat parameters passed on to the retry; everything else in the
# proxy's request dict is LiteLLM's own bookkeeping.
_PARAMS = ("model", "messages", "tools", "tool_choice", "parallel_tool_calls", "temperature",
           "top_p", "max_tokens", "max_completion_tokens", "stop", "seed", "n", "presence_penalty",
           "frequency_penalty", "logit_bias", "logprobs", "top_logprobs", "response_format",
           "reasoning_effort", "user", "stream", "stream_options", "extra_body",
           "chat_template_kwargs", "top_k", "min_p", "repetition_penalty")


def applies(data):
    return MAX_RETRIES > 0 and data.get("model") in MODELS and bool(data.get("tools"))


def _get(obj, key):
    return obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)


def chunk_state(chunk):
    """(real, held) for one stream chunk: real = it carries content other than
    blank space or a tool call; held = it must wait (anything but reasoning)."""
    real, held = False, False
    if _get(chunk, "usage"):
        held = True
    for ch in _get(chunk, "choices") or []:
        delta = _get(ch, "delta") or {}
        content = _get(delta, "content")
        if _get(delta, "tool_calls") or (content and content.strip()):
            real = True
        if content or _get(ch, "finish_reason"):
            held = True
    return real, held


def _finish(chunk):
    for ch in _get(chunk, "choices") or []:
        if _get(ch, "finish_reason"):
            return _get(ch, "finish_reason")
    return None


def response_is_empty(response):
    """A whole (non-streamed) reply with neither content nor a tool call."""
    choices = _get(response, "choices") or []
    if len(choices) != 1:
        return False
    ch = choices[0]
    msg = _get(ch, "message") or {}
    content = _get(msg, "content")
    return (not _get(msg, "tool_calls") and not (content and content.strip())
            and _get(ch, "finish_reason") != "length")


def _retry_kwargs(data, stream):
    kw = {k: data[k] for k in _PARAMS if k in data}
    kw["stream"] = stream
    if not stream:
        kw.pop("stream_options", None)
    return kw


async def _acompletion(kwargs):
    from litellm.proxy.proxy_server import llm_router
    return await llm_router.acompletion(**kwargs)


class SoofiRetry(CustomLogger):
    async def async_post_call_success_hook(self, data, user_api_key_dict, response):
        if not applies(data) or data.get("stream") or not response_is_empty(response):
            return None
        for attempt in range(1, MAX_RETRIES + 1):
            log.info("soofi_retry: empty reply from %s, retry %d/%d", data.get("model"), attempt, MAX_RETRIES)
            response = await _acompletion(_retry_kwargs(data, False))
            if not response_is_empty(response):
                break
        return response

    async def async_post_call_streaming_iterator_hook(self, user_api_key_dict, response, request_data):
        if not applies(request_data):
            async for chunk in response:
                yield chunk
            return
        stream = response
        for attempt in range(MAX_RETRIES + 1):
            held, real, finish = [], False, None
            async for chunk in stream:
                if real:
                    yield chunk
                    continue
                is_real, hold = chunk_state(chunk)
                finish = _finish(chunk) or finish
                if is_real:
                    real = True
                    for h in held:
                        yield h
                    held = []
                    yield chunk
                elif hold:
                    held.append(chunk)
                else:
                    yield chunk
            if real or finish == "length" or attempt == MAX_RETRIES:
                for h in held:
                    yield h
                return
            log.info("soofi_retry: empty reply from %s (streamed), retry %d/%d",
                     request_data.get("model"), attempt + 1, MAX_RETRIES)
            stream = await _acompletion(_retry_kwargs(request_data, True))


proxy_handler_instance = SoofiRetry()
