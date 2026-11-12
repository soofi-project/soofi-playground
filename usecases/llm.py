"""Minimal OpenAI-compatible chat client shared by the use cases.

Standard library only, so every use case runs with a bare `python3` on the
host — no venv, no `openai` package.

Env (all optional):
  BASE_URL     default http://localhost:4000/v1   LiteLLM on the host. Any
               OpenAI-compatible server works: vLLM directly
               (http://localhost:8000/v1, MODEL=soofi-s), llama.cpp
               (http://localhost:8081/v1), or `mlx_lm.server` / oMLX on a Mac.
  MODEL        default "Soofi-S (Agent Backend)"  the backend-neutral LiteLLM
               entry, reachable with either the vllm or the cpp profile up
  API_KEY      default sk-local                   LiteLLM here has no master
               key, so any value is accepted
  TEMPERATURE  default 0.2
  MAX_TOKENS   default 4096                       bounds reasoning + answer
  TIMEOUT      default 300                        seconds per request
  RETRIES      default 3                          extra attempts after a
               connection error, HTTP 5xx or 429 — the gateway's way of
               failing, not the model's. `Soofi-S (Agent Backend)` needs it:
               with one of its two deployments down, LiteLLM's ~1 s cooldown
               has expired again by the time the next reasoning turn is sent,
               so it keeps re-picking the dead one (8 of 19 runs aborted,
               2026-11-01). Timeouts and 4xx are not retried.
  THINKING     default 1                          0 = send chat_template_kwargs
               {"enable_thinking": false}, which Soofi-S's chat template
               honors (no reasoning block, much shorter turns). vLLM and
               mlx_lm.server pass it to the template; whether a gateway
               forwards it is the gateway's business — check the token counts
"""

import contextlib
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request

BASE_URL = os.environ.get("BASE_URL", "http://localhost:4000/v1").rstrip("/")
MODEL = os.environ.get("MODEL", "Soofi-S (Agent Backend)")
API_KEY = os.environ.get("API_KEY", "sk-local")
TEMPERATURE = float(os.environ.get("TEMPERATURE", "0.2"))
MAX_TOKENS = int(os.environ.get("MAX_TOKENS", "4096"))
TIMEOUT = int(os.environ.get("TIMEOUT", "300"))
RETRIES = int(os.environ.get("RETRIES", "3"))
THINKING = os.environ.get("THINKING", "1") != "0"

_THINK = re.compile(r"<think>.*?</think>", re.S)
_local = threading.local()


@contextlib.contextmanager
def overrides(thinking=None):
    """Per-thread override of THINKING, for the web UI, where each request
    picks its own mode while the env value stays the default."""
    old = getattr(_local, "thinking", None)
    _local.thinking = thinking
    try:
        yield
    finally:
        _local.thinking = old


def thinking_enabled():
    t = getattr(_local, "thinking", None)
    return THINKING if t is None else t


def chat(messages, tools=None, response_format=None, max_tokens=None):
    """One non-streaming chat completion. Returns (message, usage).

    `message` is the assistant message dict with `content` cleaned of any
    reasoning a server left inline (vLLM's nemotron_v3 parser moves it to
    `reasoning_content`; servers without a reasoning parser do not). The
    reasoning itself, wherever it came from, is in `message["reasoning"]`,
    the wall time of the successful attempt in `message["seconds"]`, and
    how many failed attempts preceded it in `message["retries"]`.
    """
    body = {
        "model": MODEL,
        "messages": messages,
        "temperature": TEMPERATURE,
        "max_tokens": max_tokens or MAX_TOKENS,
    }
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    if response_format:
        body["response_format"] = response_format
    if not thinking_enabled():
        body["chat_template_kwargs"] = {"enable_thinking": False}
    req = urllib.request.Request(
        BASE_URL + "/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + API_KEY},
    )
    attempt = 0
    while True:
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                resp = json.load(r)
            break
        except urllib.error.HTTPError as e:
            detail = "HTTP %d from %s: %s" % (e.code, BASE_URL, e.read().decode()[:500])
            retryable = e.code >= 500 or e.code == 429
        except (urllib.error.URLError, ConnectionError) as e:
            # A timeout is not a gateway hiccup; retrying it would only
            # multiply the wait, and it is worth seeing as a failure.
            reason = getattr(e, "reason", e)
            if isinstance(reason, TimeoutError):
                raise
            detail = "connection error at %s: %s" % (BASE_URL, reason)
            retryable = True
        if not retryable or attempt >= RETRIES:
            raise RuntimeError(detail) from None
        attempt += 1
        print("llm: retry %d/%d after %s" % (attempt, RETRIES, detail[:200]),
              file=sys.stderr, flush=True)
        time.sleep(2 * attempt)
    msg = resp["choices"][0]["message"]
    content = msg.get("content") or ""
    reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
    inline = _THINK.findall(content)
    if inline:
        reasoning += "\n".join(t[len("<think>"):-len("</think>")] for t in inline)
    elif "</think>" in content and "<think>" not in content:
        # The template opened the block in the prompt; only its end is here.
        reasoning += content.split("</think>")[0]
    # A reasoning block may be left inline, closed or (if max_tokens hit
    # mid-thought) not; drop it either way.
    content = _THINK.sub("", content)
    if "<think>" in content:
        content = content.split("<think>")[0]
    if "</think>" in content:
        content = content.split("</think>")[-1]
    msg["content"] = content.strip()
    msg["reasoning"] = reasoning.strip()
    msg["seconds"] = round(time.time() - t0, 2)
    msg["retries"] = attempt
    msg["finish_reason"] = resp["choices"][0].get("finish_reason")
    return msg, resp.get("usage", {})


def extract_json(text):
    """The first JSON object in `text`, tolerating ```json fences and prose
    around it. Raises ValueError if there is none."""
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fenced:
        return json.loads(fenced.group(1))
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object in model output")
    obj, _ = json.JSONDecoder().raw_decode(text[start:])
    return obj


def normalize(text):
    """Fold the typographic characters models like to emit (no-break and
    narrow spaces, non-breaking hyphens, typographic dashes) to plain ASCII,
    so substring scoring does not miss "HLP\u202f46" for "HLP 46"."""
    text = re.sub(r"[\u00a0\u2007\u2009\u200a\u202f]", " ", text)
    return re.sub(r"[\u2010\u2011\u2012\u2013]", "-", text)


def out_dir(name):
    """files/usecases/<name>/ — gitignored like everything under files/."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    d = os.environ.get("OUT") or os.path.join(root, "files", "usecases", name)
    os.makedirs(d, exist_ok=True)
    return d


def describe():
    return "%s @ %s%s" % (MODEL, BASE_URL, "" if THINKING else "  (thinking off)")
