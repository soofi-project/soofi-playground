"""Checks litellm/soofi_retry.py without a backend, inside the LiteLLM image:

  docker compose exec litellm python /app/test_soofi_retry.py

Fake streams of litellm ModelResponseStream chunks go through the iterator
hook, with the router call replaced by a queue of further fake replies.
"""
import asyncio
import sys

sys.path.insert(0, "/app")
import soofi_retry  # noqa: E402
from litellm.types.utils import ModelResponse, ModelResponseStream  # noqa: E402

MODEL = "Soofi-S (Agent Backend)"
TOOLS = [{"type": "function", "function": {"name": "bash", "parameters": {"type": "object"}}}]


def chunk(reasoning=None, content=None, tool=None, finish=None):
    delta = {}
    if reasoning:
        delta["reasoning_content"] = reasoning
    if content is not None:
        delta["content"] = content
    if tool:
        delta["tool_calls"] = [{"index": 0, "id": "c1", "type": "function",
                                "function": {"name": tool, "arguments": "{}"}}]
    return ModelResponseStream(choices=[{"index": 0, "delta": delta, "finish_reason": finish}])


EMPTY = [chunk("think"), chunk("ing\n</tool_call>"), chunk(content="\n"), chunk(finish="stop")]
TOOL = [chunk("plan"), chunk(content="\n"), chunk(tool="bash"), chunk(finish="tool_calls")]
TEXT = [chunk("plan"), chunk(content="Done."), chunk(finish="stop")]
LENGTH = [chunk("long"), chunk(finish="length")]


async def agen(chunks):
    for c in chunks:
        yield c


def summary(chunks):
    out = []
    for c in chunks:
        ch = c.choices[0]
        d = ch.delta
        out.append("R" if getattr(d, "reasoning_content", None) else
                   "T" if d.tool_calls else "C" if d.content and d.content.strip() else
                   "F" if ch.finish_reason else "b")
    return "".join(out)


async def run_stream(first, retries, data=None):
    queue = [agen(r) for r in retries]
    calls = []

    async def fake(kwargs):
        calls.append(kwargs)
        return queue.pop(0)
    soofi_retry._acompletion = fake
    data = data or {"model": MODEL, "tools": TOOLS, "messages": [], "stream": True,
                    "litellm_call_id": "x", "metadata": {}}
    got = [c async for c in soofi_retry.proxy_handler_instance.async_post_call_streaming_iterator_hook(
        None, agen(first), data)]
    return summary(got), calls


def whole(content=None, tool=None, finish="stop"):
    msg = {"role": "assistant", "content": content}
    if tool:
        msg["tool_calls"] = [{"id": "c1", "type": "function", "function": {"name": tool, "arguments": "{}"}}]
    return ModelResponse(choices=[{"index": 0, "message": msg, "finish_reason": finish}])


async def run_whole(first, retries, data=None):
    queue = list(retries)

    async def fake(kwargs):
        assert kwargs["stream"] is False and "litellm_call_id" not in kwargs
        return queue.pop(0)
    soofi_retry._acompletion = fake
    data = data or {"model": MODEL, "tools": TOOLS, "messages": [], "litellm_call_id": "x"}
    r = await soofi_retry.proxy_handler_instance.async_post_call_success_hook(data, None, first)
    return r, len(retries) - len(queue)


async def main():
    bad = 0

    def check(name, got, want):
        nonlocal bad
        ok = got == want
        bad += not ok
        print("%-28s %s  got=%r want=%r" % (name, "ok  " if ok else "FAIL", got, want))

    s, calls = await run_stream(TOOL, [])
    check("stream tool call", (s, len(calls)), ("RbTF", 0))
    s, calls = await run_stream(TEXT, [])
    check("stream text", (s, len(calls)), ("RCF", 0))
    s, calls = await run_stream(EMPTY, [TOOL])
    check("stream empty -> tool", (s, len(calls)), ("RRRbTF", 1))
    check("retry kwargs clean", sorted(calls[0]), ["messages", "model", "stream", "tools"])
    s, calls = await run_stream(EMPTY, [EMPTY, EMPTY])
    check("stream empty x3 -> last", (s, len(calls)), ("RRRRRRbF", 2))
    s, calls = await run_stream(EMPTY, [EMPTY, TEXT])
    check("stream empty x2 -> text", (s, len(calls)), ("RRRRRCF", 2))
    s, calls = await run_stream(LENGTH, [TOOL])
    check("stream length: no retry", (s, len(calls)), ("RF", 0))
    s, calls = await run_stream(EMPTY, [TOOL], {"model": "Soofi-S (Agent Backend raw)", "tools": TOOLS})
    check("raw model: untouched", (s, len(calls)), ("RRbF", 0))
    s, calls = await run_stream(EMPTY, [TOOL], {"model": "Soofi-S (vLLM noretry)", "tools": TOOLS})
    check("noretry model: untouched", (s, len(calls)), ("RRbF", 0))
    s, calls = await run_stream(EMPTY, [TOOL], {"model": "Soofi-S (vLLM)", "tools": TOOLS})
    check("vLLM model: retried", (s, len(calls)), ("RRRbTF", 1))
    s, calls = await run_stream(EMPTY, [TOOL], {"model": MODEL, "messages": []})
    check("no tools: untouched", (s, len(calls)), ("RRbF", 0))

    r, n = await run_whole(whole(content=""), [whole(tool="bash")])
    check("whole empty -> tool", (n, bool(r.choices[0].message.tool_calls)), (1, True))
    r, n = await run_whole(whole(content="Done."), [])
    check("whole text", (n, r), (0, None))
    r, n = await run_whole(whole(content=None, finish="length"), [])
    check("whole length: no retry", (n, r), (0, None))
    r, n = await run_whole(whole(content=" "), [whole(), whole()])
    check("whole empty x3 -> last", (n, r.choices[0].message.content), (2, None))

    print("FAILED: %d" % bad if bad else "all ok")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
