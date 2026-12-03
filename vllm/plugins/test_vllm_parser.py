"""Checks soofi_qwen3_coder inside the vLLM image, without a GPU or server.

  vllm/plugins/test_vllm_parser.sh     (runs this file in vllm/vllm-openai:v0.34.0)

Builds the parser the way `vllm serve --tool-parser-plugin ... --tool-call-parser
soofi_qwen3_coder --reasoning-parser nemotron_v3` does (ParserManager.get_parser)
and feeds it model output token by token through parse_delta(), as the chat
serving layer does, and once whole through parse(). Every case is also run
through plain qwen3_coder: anything but the JSON text cases must come out
identical. All cases run twice, with MAP_TERMINUS off and on; the Terminus
cases convert only when it is on. A third pass requests the raw model name
(RAW_MODELS): every case, with MAP_TERMINUS on, must come out exactly as
plain qwen3_coder, including when the first content arrives. REASONING_CASES end inside the
reasoning (no </think>): with MAP_REASONING on, the shell-like ones become a
call, everything else and every case with it off or for the raw name must come
out exactly as plain qwen3_coder. LONE cases (one unpaired fence) convert
only in the pass with LONE_FENCE on (MAP_TERMINUS on as well); with it off,
and for the raw name with it on, they must come out as plain qwen3_coder.
"""
import json
import sys

from vllm.entrypoints.openai.chat_completion.protocol import ChatCompletionRequest
from vllm.parser.parser_manager import ParserManager
from vllm.tokenizers import get_tokenizer
from vllm.tool_parsers import ToolParserManager

ToolParserManager.import_tool_parser("/plugins/soofi_qwen3_coder.py")
tok = get_tokenizer("/model", trust_remote_code=True)

TOOLS = [
    {"type": "function", "function": {"name": "read_file", "parameters": {
        "type": "object", "properties": {"path": {"type": "string"}, "offset": {"type": "integer"},
                                         "limit": {"type": "integer"}}, "required": ["path"]}}},
    {"type": "function", "function": {"name": "terminal", "parameters": {
        "type": "object", "properties": {"command": {"type": "string"}, "workdir": {"type": "string"},
                                         "background": {"type": "boolean"}}, "required": ["command"]}}},
]
XML = ("<tool_call>\n<function=read_file>\n<parameter=path>\n/workspace/README.md\n"
       "</parameter>\n</function>\n</tool_call>")
CASES = {
    # name: (content after </think>, expected tool calls from soofi or None
    #        [, expected content next to them; Terminus cases, only with MAP_TERMINUS])
    "xml": (XML, [("read_file", {"path": "/workspace/README.md"})]),
    "plain": ("Done: the tests pass and the fix is committed.", None),
    "json-tool": ('\n{\n  "tool": "read_file",\n  "path": "/workspace/README.md"\n}',
                  [("read_file", {"path": "/workspace/README.md"})]),
    "json-name-args": ('{"name": "terminal", "arguments": {"command": "ls -la", "workdir": "/w"}}',
                       [("terminal", {"command": "ls -la", "workdir": "/w"})]),
    "json-fenced-two": ('```json\n{"tool": "terminal", "command": "ls"}\n{"tool": "read_file", '
                        '"parameters": {"path": "a.txt"}}\n```',
                        [("terminal", {"command": "ls"}), ("read_file", {"path": "a.txt"})]),
    "json-noname": ('{"command": "cat README.md", "background": false}',
                    [("terminal", {"command": "cat README.md", "background": False})]),
    "json-unknown-tool": ('{"tool": "finish", "result": "done"}', None),
    "json-answer": ('{"ergebnis": 42}', None),
    "terminus": ('{"analysis": "Look first.", "plan": "List, then read.", "commands": [{"keystrokes": '
                 '"cd /w\\n", "duration": 0.1}, {"keystrokes": "cat <<EOF > a.txt\\nx\\nEOF\\n"}], '
                 '"task_complete": false}',
                 [("terminal", {"command": "cd /w\ncat <<EOF > a.txt\nx\nEOF"})], "Look first.\n\nList, then read."),
    "terminus-fenced": ('```json\n{"analysis": "", "plan": "", "commands": [{"keystrokes": "ls\\n"}]}\n```',
                        [("terminal", {"command": "ls"})], ""),
    "terminus-done": ('{"analysis": "x", "plan": "y", "commands": [{"keystrokes": "ls\\n"}], '
                      '"task_complete": true}', None),
    "terminus-ctrl": ('{"analysis": "x", "plan": "y", "commands": [{"keystrokes": "C-c"}]}', None),
    "terminus-none": ('{"analysis": "x", "plan": "y", "commands": []}', None),
    "terminus-code": ('{"analysis": "x", "plan": "y", "code": "print(1)", "commands": [{"keystrokes": "ls\\n"}]}', None),
    "json-then-text": ('{"tool": "terminal", "command": "ls"}\nThen I will read the files.', None),
    "code-fence": ("```python\nprint(1)\n```\nThat prints 1.", None),
    # LONE_FENCE (marathon__Zohfrmk, final-20261110, k=10)
    "lone-close": ('\n{\n  "tool": "terminal",\n  "command": "cat README.md",\n  "workdir": "/w"\n}\n```',
                   [("terminal", {"command": "cat README.md", "workdir": "/w"})]),
    "lone-open": ('```json\n{"tool": "read_file", "path": "a.txt"}', [("read_file", {"path": "a.txt"})]),
    "lone-terminus": ('{"analysis": "", "plan": "", "commands": [{"keystrokes": "ls\\n"}]}\n```',
                      [("terminal", {"command": "ls"})], ""),
    "lone-text": ("Done: the tests pass.\n```", None),
    "lone-then-text": ('{"tool": "terminal", "command": "ls"}\n```\nThen I will read.', None),
    "lone-two-fences": ('{"tool": "terminal", "command": "ls"}\n```\n```', None),
}
LONE = {"lone-close", "lone-open", "lone-terminus"}

TAIL = "\n</parameter>\n</function>\n</tool_call>"
REASONING_CASES = {
    # name: (whole model output, expected tool calls with MAP_REASONING or None)
    "r-command": ("Let me list.\n\nls -la tests/" + TAIL, [("terminal", {"command": "ls -la tests/"})]),
    "r-imend": ("Let me list.\n\ncat lib/parse.sh" + TAIL + "<|im_end|>",
                [("terminal", {"command": "cat lib/parse.sh"})]),
    "r-workdir": ("Check.\n\ngrep -r x lib/\n</parameter>\n<parameter=workdir>\n/w/lager" + TAIL,
                  [("terminal", {"command": "grep -r x lib/", "workdir": "/w/lager"})]),
    "r-prose": ("Hmm.\n\nI need to add -n for numeric sort." + TAIL, None),
    "r-done": ("No further actions needed." + TAIL, None),
    "r-noblank": ("ls -la" + TAIL, None),
    "r-plain": ("Just thinking, no call at all.", None),
    "r-unknown-param": ("x\n\nls\n</parameter>\n<parameter=timeout>\n5" + TAIL, None),
}


MODEL = "soofi-s"


def request():
    return ChatCompletionRequest(model=MODEL, messages=[{"role": "user", "content": "x"}],
                                 tools=TOOLS, stream=True)


def parser_cls(name):
    return ParserManager.get_parser(tool_parser_name=name, reasoning_parser_name="nemotron_v3",
                                    enable_auto_tools=True, model_name="soofi-s")


def stream(cls, text):
    req = request()
    p = cls(tok, req.tools)
    ids = tok.encode(text, add_special_tokens=False)
    content, calls, first_content_at, prev = "", {}, None, ""
    for i in range(len(ids)):
        cur = tok.decode(ids[: i + 1], skip_special_tokens=False)
        d = p.parse_delta(delta_text=cur[len(prev):], delta_token_ids=[ids[i]], request=req,
                          prompt_token_ids=[], finished=i == len(ids) - 1)
        prev = cur
        if d is None:
            continue
        if d.content:
            content += d.content
            if first_content_at is None:
                first_content_at = i
        for tc in d.tool_calls or []:
            c = calls.setdefault(tc.index, ["", ""])
            c[0] += (tc.function.name or "") if tc.function else ""
            c[1] += (tc.function.arguments or "") if tc.function else ""
    out = [(n, json.loads(a or "{}")) for n, a in (calls[k] for k in sorted(calls))]
    return content, out, first_content_at, len(ids)


def whole(cls, text):
    req = request()
    req.stream = False
    _, content, calls = cls(tok, req.tools).parse(text, req, enable_auto_tools=True)
    return content or "", [(c.name, json.loads(c.arguments)) for c in calls or []]


def main():
    soofi, stock = parser_cls("soofi_qwen3_coder"), parser_cls("qwen3_coder")
    print("parser classes:", soofi.tool_parser_cls.__name__, "/", stock.tool_parser_cls.__name__)
    module = soofi.tool_parser_cls.extract_tool_calls.__globals__
    bad = 0
    for terminus in (False, True):
        module["MAP_TERMINUS"] = terminus
        print("MAP_TERMINUS =", terminus)
        bad += run_cases(soofi, stock, terminus)
    module["LONE_FENCE"] = True
    print("MAP_TERMINUS = True, LONE_FENCE = True")
    bad += run_cases(soofi, stock, True, lone=True)
    global MODEL
    MODEL = "soofi-s-raw"
    print("model =", MODEL, "(raw), MAP_TERMINUS = True, LONE_FENCE = True")
    bad += run_cases(soofi, stock, True, raw=True)
    module["LONE_FENCE"] = False
    for on in (False, True):
        module["MAP_REASONING"] = on
        for MODEL in ("soofi-s", "soofi-s-raw"):
            print("reasoning cases: MAP_REASONING =", on, "model =", MODEL)
            bad += run_reasoning(soofi, stock, on and MODEL == "soofi-s")
    print("FAILED: %d" % bad if bad else "all ok")
    return 1 if bad else 0


def run_cases(soofi, stock, terminus, raw=False, lone=False):
    bad = 0
    for name, (body, want, *rest) in CASES.items():
        want_content = rest[0] if rest else ""
        if (rest and not terminus) or raw or (name in LONE and not lone):
            want = None
        text = "Some reasoning.\n</think>\n" + body
        s_content, s_calls, s_first, n = stream(soofi, text)
        q_content, q_calls, q_first, _ = stream(stock, text)
        w_content, w_calls = whole(soofi, text)
        wq_content, wq_calls = whole(stock, text)
        if want is None:
            ok = (s_content, s_calls) == (q_content, q_calls) and (w_content, w_calls) == (wq_content, wq_calls)
            if raw:
                ok = ok and s_first == q_first
        else:
            ok = (s_calls == want and s_content.strip() == want_content
                  and w_calls == want and w_content.strip() == want_content)
        delay = "" if s_first is None or q_first is None else " first content at token %d/%d (stock %d)" % (s_first, n, q_first)
        print("%-18s %s  calls=%s content=%r%s" % (name, "ok  " if ok else "FAIL", s_calls,
                                                     s_content[:60], delay))
        if not ok:
            bad += 1
            print("    stock: calls=%s content=%r" % (q_calls, q_content[:80]))
            print("    whole: soofi calls=%s content=%r / stock calls=%s" % (w_calls, w_content[:60], wq_calls))
    return bad


def run_reasoning(soofi, stock, convert):
    bad = 0
    for name, (text, want) in REASONING_CASES.items():
        s_content, s_calls, _, _ = stream(soofi, text)
        q_content, q_calls, _, _ = stream(stock, text)
        w_content, w_calls = whole(soofi, text)
        wq_content, wq_calls = whole(stock, text)
        if want is None or not convert:
            ok = (s_content, s_calls) == (q_content, q_calls) and (w_content, w_calls) == (wq_content, wq_calls)
        else:
            ok = s_calls == want and w_calls == want and not s_content.strip() and not w_content.strip()
        print("%-18s %s  calls=%s whole=%s" % (name, "ok  " if ok else "FAIL", s_calls, w_calls))
        if not ok:
            bad += 1
            print("    stock: calls=%s content=%r / whole %s %r" % (q_calls, q_content[:60], wq_calls, wq_content[:60]))
    return bad


if __name__ == "__main__":
    sys.exit(main())
