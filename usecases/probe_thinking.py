#!/usr/bin/env python3
"""Check whether THINKING=0 reaches the chat template through this endpoint.

Sends the same tiny prompt twice — reasoning on, and with
chat_template_kwargs {"enable_thinking": false} — and compares. Honored
means the second response carries no reasoning (neither a
`reasoning_content`/`reasoning` field nor an inline <think> block) while
the first one does. Prints one JSON object; used by run_all.sh, also
useful on its own after a LiteLLM or vLLM upgrade.

Env: as ../llm.py (BASE_URL, MODEL, API_KEY).
"""

import json
import os
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import llm  # noqa: E402

PROMPT = [{"role": "user", "content": "Wie viel ist 17 + 25? Antworte nur mit der Zahl."}]


def raw(extra):
    body = {"model": llm.MODEL, "messages": PROMPT, "max_tokens": 1024,
            "temperature": 0, **extra}
    req = urllib.request.Request(
        llm.BASE_URL + "/chat/completions", data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + llm.API_KEY})
    with urllib.request.urlopen(req, timeout=llm.TIMEOUT) as r:
        resp = json.load(r)
    msg = resp["choices"][0]["message"]
    reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
    content = msg.get("content") or ""
    return {"has_reasoning": bool(reasoning.strip()) or "</think>" in content,
            "completion_tokens": resp.get("usage", {}).get("completion_tokens"),
            "content": content[-200:],
            "server": resp.get("system_fingerprint") or resp.get("model")}


def main():
    result = {"base_url": llm.BASE_URL, "model": llm.MODEL, "reachable": False,
              "thinking_off_honored": False}
    try:
        on = raw({})
        off = raw({"chat_template_kwargs": {"enable_thinking": False}})
    except Exception as e:  # noqa: BLE001 — report, never crash the runner
        result["error"] = str(e)[:500]
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    result.update(reachable=True, thinking_on=on, thinking_off=off,
                  thinking_off_honored=on["has_reasoning"] and not off["has_reasoning"])
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
