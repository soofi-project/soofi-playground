"""vLLM tool parser `soofi_qwen3_coder`: qwen3_coder plus tool calls written as JSON text.

Served by soofi-playground's vLLM since 2026-11-08 (vllm/plugins/, mounted at
/plugins by docker/serving.yml). Soofi-S sometimes writes a tool call into its
reply text instead of the qwen3_coder XML (form "JSON call":
{"tool": "read_file", "path": ...} or {"name": ..., "arguments": {...}}).
A harness then sees a final answer and nothing runs.
This parser runs vLLM's own qwen3_coder parser first and, only when that
finds no call, turns a reply that consists of nothing but such JSON into
tool calls. Resampling such a reply instead does not reliably fix it.

Strict, to keep false alarms (a JSON example in an explanation) away:
  - the whole content is one or more JSON objects, optionally in one
    ```json fence, nothing else around them;
  - every object names an offered tool: "name" / "tool" / "tool_name",
    {"function": {"name", "arguments"}}, or a {"tool_calls": [...]} list
    (where "type" may carry the name);
  - arguments come from "arguments" / "parameters" / "args" / "input"
    (object or JSON string), else from the object's other keys;
  - every required parameter is present and no key lies outside the
    tool's schema properties.
If any object fails, the content stays text.

Option MAP_TERMINUS (environment SOOFI_MAP_TERMINUS=1 in the vLLM
container, read at start; off by default): a reply in Terminus-2's protocol,
{"analysis", "plan", "commands": [{"keystrokes", "duration"}],
"task_complete"}, becomes one call to the offered shell tool. That is a
translation, not a format fix, so it is narrow:
  - exactly one offered tool takes only "command" (a string) as required
    parameter (Hermes' terminal, opencode's bash);
  - the reply is one such object and nothing else, with no other keys;
    "task_complete" is absent or false;
  - at least one command, every keystrokes a string that ends in a newline
    and has no other control characters (no C-c, no input for a running
    program).
The keystrokes are joined into one command (Terminus types them into one
shell one after the other, so a cd carries over), "duration" is dropped,
and "analysis" and "plan" become the reply text next to the call.
Left as text: no commands, task_complete true, extra keys ("code",
"tool_calls").

Option MAP_REASONING (environment SOOFI_MAP_REASONING=1, read at start; off
by default): a call whose start the model left out. Soofi-S sometimes ends its
reasoning with only the end of a qwen3_coder call, no </think> and no
<tool_call>, <function=...> or <parameter=...> before it:

  ...Let's list.\n\nls -la tests/\n</parameter>\n</function>\n</tool_call>

The reply has no content and no call, and a harness takes it as the end
unless it retries. Reproduced through /v1/completions without any parser, so
it is the model, not vLLM. Converted only when what stands between the last
blank line and the closing tags reads as shell, so it becomes one call to the
offered shell tool (the same tool MAP_TERMINUS uses):
  - the reasoning ends with "</parameter></function></tool_call>" (blank
    space and <|im_end|> allowed), there is no content and no call;
  - the part before the closing tags has no other call markup;
  - every line after the last blank line starts like a command (lower case,
    ".", "/" or "~"), has no "<" and does not end a sentence ("word." / ":"
    / "?" / "!"); prose ("I need to add -n.", "No further actions needed.")
    stays as it is;
  - further <parameter=name> blocks between the closing tags are taken if the
    shell tool's schema has that string property (opencode's workdir).
In practice the converted commands are ls, cat, grep and find; prose stays.
The reasoning is streamed before the decision, so it still carries the tags.
vLLM hands a tool parser no reasoning: this module wraps DelegatingParser's
parse() and parse_delta() for parsers whose tool parser is this one, keeps the
raw text of the stream, and adds the call to the last chunk.

Option LONE_FENCE (environment SOOFI_LONE_FENCE=1, read at start; off by
default): JSON calls with a single, unpaired fence. Soofi-S often closes a
reply with ``` it never opened, also below its final reports; for a JSON
call the strict rule above then keeps it as text:

  {"tool": "terminal", "command": "cat README.md", "workdir": "/w"}\n```

With the option on, a content that holds exactly one ``` either at its
very end (closing only) or at its very start as ``` or ```json plus newline
(opening only) is matched without it; every other rule stays as it is, so
JSON with text around it or a lone fence in the middle stays text. Checked
against captured replies: it converts tool calls that otherwise ended a run
as not done, and no final report that merely ends with a lone fence.
Streaming needs nothing extra: such content starts with "{" or a fence and is
held back anyway.

Raw names (environment SOOFI_RAW_MODELS, comma-separated served model names,
default "soofi-s-raw"): a request for one of them is parsed exactly as plain
qwen3_coder does, with no conversion and no holding back. vLLM serves the
model under both names (docker/serving.yml), so an A/B of the parser runs
both conditions at the same time on the same engine.

Streaming: content whose first non-blank characters can start such JSON is
held back until the stream ends, then sent as tool calls or, unchanged, as
text in the final chunk (vLLM's DelegatingParser merges finish_streaming()
into it and sets finish_reason "tool_calls"). Text that cannot be JSON is
not delayed.

Serving (vLLM 0.34.0, also 0.26.0; docker/serving.yml with .env's VLLM_TOOL_* values):
  --tool-parser-plugin /plugins/soofi_qwen3_coder.py
  --tool-call-parser soofi_qwen3_coder
Each conversion is logged as "soofi_qwen3_coder: converted ...".

match_text_calls(), match_terminus() and below need only the standard library, so
they can run on the host against captured replies; the vLLM class is defined
only when vLLM is importable.
"""
from __future__ import annotations

import json
import os
import re

ARG_KEYS = ("arguments", "parameters", "args", "input")
NAME_KEYS = ("name", "tool", "tool_name")
# Keys the model adds to describe a call, outside the schema; dropped when
# DROP_COSMETIC is on instead of rejecting the call.
COSMETIC_KEYS = ("description", "title")
DROP_COSMETIC = True
# An object without a tool name ({"command": "ls"}) is taken as a call to the
# one offered tool whose schema accepts it, if exactly one does.
INFER_NAME = True
MAP_TERMINUS = os.environ.get("SOOFI_MAP_TERMINUS", "") == "1"
MAP_REASONING = os.environ.get("SOOFI_MAP_REASONING", "") == "1"
LONE_FENCE = os.environ.get("SOOFI_LONE_FENCE", "") == "1"
RAW_MODELS = frozenset(m.strip() for m in os.environ.get("SOOFI_RAW_MODELS", "soofi-s-raw").split(",")
                       if m.strip())
TERMINUS_KEYS = {"analysis", "plan", "commands", "task_complete"}
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
FENCE = re.compile(r"\A```(?:json)?[ \t]*\n(.*?)\n?```\Z", re.S)
LONE_OPEN = re.compile(r"\A```(?:json)?[ \t]*\n(.*)\Z", re.S)
LONE_CLOSE = re.compile(r"\A(.*?)\n?```\Z", re.S)
_DEC = json.JSONDecoder()


def tool_schemas(tools):
    """{name: parameters schema} from a request's tools (dicts or vLLM models)."""
    out = {}
    for t in tools or []:
        if not isinstance(t, dict):
            t = t.model_dump() if hasattr(t, "model_dump") else vars(t)
        fn = t.get("function") or t
        if fn.get("name"):
            out[fn["name"]] = fn.get("parameters") or {}
    return out


def _objects(text, lone_fence=None):
    s = text.strip()
    m = FENCE.match(s)
    if not m and (LONE_FENCE if lone_fence is None else lone_fence) and s.count("```") == 1:
        m = LONE_OPEN.match(s) or LONE_CLOSE.match(s)
    if m:
        s = m.group(1).strip()
    objs, i = [], 0
    while i < len(s):
        try:
            obj, end = _DEC.raw_decode(s, i)
        except ValueError:
            return None
        if not isinstance(obj, dict):
            return None
        objs.append(obj)
        i = end
        while i < len(s) and s[i].isspace():
            i += 1
    return objs or None


def _fits(args, schema):
    props = schema.get("properties") or {}
    return (all(k in props for k in args)
            and all(k in args for k in schema.get("required") or []))


def _one(obj, schemas, type_is_name=False):
    o = dict(obj)
    if isinstance(o.get("function"), dict) and o.get("type", "function") == "function":
        o = dict(o["function"])
    o.pop("id", None)
    name = None
    for k in NAME_KEYS + (("type",) if type_is_name else ()):
        if isinstance(o.get(k), str) and o[k] in schemas:
            name = o.pop(k)
            break
    if name is None:
        if not INFER_NAME or any(k in o for k in NAME_KEYS + ARG_KEYS + ("type",)):
            return None
        args = _clean(o, None)
        fits = [n for n, sch in schemas.items() if args and _fits(args, sch)]
        return (fits[0], args) if len(fits) == 1 else None
    if type_is_name or o.get("type") == "function":
        o.pop("type", None)
    keys = [k for k in ARG_KEYS if k in o]
    if keys:
        if len(o) != 1:
            return None
        args = o[keys[0]]
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                return None
    else:
        args = o
    if not isinstance(args, dict):
        return None
    args = _clean(args, schemas[name])
    return (name, args) if _fits(args, schemas[name]) else None


def _clean(args, schema):
    if not DROP_COSMETIC:
        return args
    props = (schema or {}).get("properties") or {}
    return {k: v for k, v in args.items() if k in props or k not in COSMETIC_KEYS}


def match_text_calls(content, tools, lone_fence=None):
    """[(tool name, arguments dict)] if `content` is nothing but JSON tool
    calls to offered tools, else None. `lone_fence`: default LONE_FENCE."""
    schemas = tool_schemas(tools)
    if not schemas or not content or "{" not in content:
        return None
    objs = _objects(content, lone_fence)
    if not objs:
        return None
    calls = []
    for obj in objs:
        if set(obj) == {"tool_calls"} and isinstance(obj["tool_calls"], list):
            items = [(x, True) for x in obj["tool_calls"]]
        else:
            items = [(obj, False)]
        for item, in_list in items:
            if not isinstance(item, dict):
                return None
            call = _one(item, schemas, type_is_name=in_list)
            if call is None:
                return None
            calls.append(call)
    return calls or None


def _shell_tool(schemas):
    shells = [n for n, sch in schemas.items()
              if (sch.get("required") or []) == ["command"]
              and ((sch.get("properties") or {}).get("command") or {}).get("type") == "string"]
    return shells[0] if len(shells) == 1 else None


def match_terminus(content, tools, lone_fence=None):
    """(text, [(shell tool, {"command": ...})]) if `content` is one reply in
    Terminus-2's protocol that maps safely onto the offered shell tool, else
    None. Independent of MAP_TERMINUS; `lone_fence`: default LONE_FENCE."""
    schemas = tool_schemas(tools)
    shell = _shell_tool(schemas)
    if shell is None or not content or '"commands"' not in content:
        return None
    objs = _objects(content, lone_fence)
    if not objs or len(objs) != 1:
        return None
    o = objs[0]
    cmds = o.get("commands")
    if (not set(o) <= TERMINUS_KEYS or o.get("task_complete") not in (None, False)
            or not isinstance(cmds, list) or not cmds):
        return None
    keys = []
    for c in cmds:
        k = c.get("keystrokes") if isinstance(c, dict) else None
        if (not isinstance(k, str) or not set(c) <= {"keystrokes", "duration"}
                or not k.strip() or not k.endswith("\n") or _CONTROL.search(k)):
            return None
        keys.append(k)
    text = "\n\n".join(o[k].strip() for k in ("analysis", "plan")
                        if isinstance(o.get(k), str) and o[k].strip())
    return text, [(shell, {"command": "".join(keys).rstrip("\n")})]


_REASONING_TAIL = re.compile(r"\n</parameter>\s*</function>\s*</tool_call>\s*(?:<\|im_end\|>)?\s*\Z")
_EXTRA_PARAM = re.compile(r"\n</parameter>\s*<parameter=([A-Za-z_][\w-]*)>\n")
_SHELL_LINE = re.compile(r"\A[a-z./~][^<]*\Z")
_SENTENCE_END = re.compile(r"[A-Za-z][.:!?]\Z")
_CALL_MARKUP = ("<tool_call>", "</tool_call>", "<function=", "</function>", "<parameter=", "</parameter>")


def match_reasoning(reasoning, tools):
    """[(shell tool, arguments)] if `reasoning` ends with the closing tags of a
    call whose start the model left out and the rest reads as shell (see
    MAP_REASONING), else None. Independent of MAP_REASONING."""
    schemas = tool_schemas(tools)
    shell = _shell_tool(schemas)
    if shell is None or not reasoning or "</tool_call>" not in reasoning:
        return None
    m = _REASONING_TAIL.search(reasoning)
    if not m:
        return None
    parts = _EXTRA_PARAM.split(reasoning[:m.start()])
    head, extra = parts[0], parts[1:]
    if any(t in head for t in _CALL_MARKUP) or "\n\n" not in head:
        return None
    lines = [ln.strip() for ln in head.rsplit("\n\n", 1)[1].strip().split("\n")]
    if not lines or not all(ln and _SHELL_LINE.match(ln) and not _SENTENCE_END.search(ln) for ln in lines):
        return None
    args = {"command": "\n".join(lines)}
    props = schemas[shell].get("properties") or {}
    for name, value in zip(extra[::2], extra[1::2]):
        value = value.strip()
        if (name in args or (props.get(name) or {}).get("type") != "string"
                or not value or "\n" in value or any(t in value for t in _CALL_MARKUP)):
            return None
        args[name] = value
    return [(shell, args)] if _fits(args, schemas[shell]) else None


def match_reply(content, tools, terminus=None, lone_fence=None):
    """(text or None, calls, kind) for a reply qwen3_coder found no call in:
    kind "JSON" (match_text_calls) or "Terminus" (match_terminus, only if
    `terminus`, default MAP_TERMINUS); None if neither applies. `lone_fence`
    (default LONE_FENCE) tolerates one unpaired fence in both."""
    calls = match_text_calls(content, tools, lone_fence)
    if calls:
        return None, calls, "JSON"
    if MAP_TERMINUS if terminus is None else terminus:
        m = match_terminus(content, tools, lone_fence)
        if m:
            return (m[0] or None), m[1], "Terminus"
    return None


_PREFIXES = ("{", "```json", "```\n{")


def could_start_call(s):
    """Can text starting with `s` (leading blanks removed) still be one?"""
    return any(s.startswith(p) or p.startswith(s) for p in _PREFIXES)


try:
    import vllm  # noqa: F401
except ImportError:  # host: only the matching functions above are used
    Qwen3EngineToolParser = None
else:
    # Inside vLLM a failing import must surface: swallowing it left the parser
    # unregistered and the server refused to start with a misleading message.
    try:  # vLLM >= 0.34 (0.33?) moved the protocol classes here
        from vllm.entrypoints.generate.base.protocol import (
            DeltaFunctionCall,
            DeltaMessage,
            DeltaToolCall,
            ExtractedToolCallInformation,
            FunctionCall,
            ToolCall,
            make_tool_call_id,
        )
    except ImportError:  # vLLM 0.26
        from vllm.entrypoints.openai.engine.protocol import (
            DeltaFunctionCall,
            DeltaMessage,
            DeltaToolCall,
            ExtractedToolCallInformation,
            FunctionCall,
            ToolCall,
            make_tool_call_id,
        )
    from vllm.logger import init_logger
    from vllm.parser.abstract_parser import DelegatingParser
    from vllm.tool_parsers import ToolParserManager
    from vllm.tool_parsers.qwen3_engine_tool_parser import Qwen3EngineToolParser

if Qwen3EngineToolParser is not None:
    # Under "vllm." so that vLLM's log handler prints it (a plugin module is
    # imported by file name, outside the vllm package).
    logger = init_logger("vllm.plugins.soofi_qwen3_coder")

    def _args_json(args):
        return json.dumps(args, ensure_ascii=False)

    @ToolParserManager.register_module("soofi_qwen3_coder")
    class SoofiQwen3CoderToolParser(Qwen3EngineToolParser):
        def __init__(self, tokenizer, tools=None, **kwargs):
            super().__init__(tokenizer, tools, **kwargs)
            self._soofi_tools = tools
            self._soofi_request = None
            self._soofi_hold = None  # None: undecided, True: holding, False: passing
            self._soofi_buf = ""
            self._soofi_real_calls = False

        def _soofi_tool_list(self, request):
            return self._soofi_tools or getattr(request, "tools", None)

        def extract_tool_calls(self, model_output, request):
            info = super().extract_tool_calls(model_output, request)
            if info.tools_called or getattr(request, "model", None) in RAW_MODELS:
                return info
            text = info.content if info.content is not None else model_output
            m = match_reply(text, self._soofi_tool_list(request))
            if not m:
                return info
            content, calls, kind = m
            logger.warning("soofi_qwen3_coder: converted %d %s text call(s): %s",
                           len(calls), kind, ", ".join(n for n, _ in calls))
            return ExtractedToolCallInformation(
                tools_called=True,
                tool_calls=[ToolCall(function=FunctionCall(name=n, arguments=_args_json(a)))
                            for n, a in calls],
                content=content,
            )

        def extract_tool_calls_streaming(self, previous_text, current_text, delta_text,
                                         previous_token_ids, current_token_ids,
                                         delta_token_ids, request):
            self._soofi_request = request
            if getattr(request, "model", None) in RAW_MODELS:
                self._soofi_hold = False  # plain qwen3_coder: pass everything through
            delta = super().extract_tool_calls_streaming(
                previous_text, current_text, delta_text, previous_token_ids,
                current_token_ids, delta_token_ids, request)
            return self._soofi_filter(delta)

        def _soofi_filter(self, delta):
            if delta is None or self._soofi_hold is False:
                return delta
            if delta.tool_calls:
                # A real call: give back what was held, stop holding.
                self._soofi_real_calls = True
                held, self._soofi_buf, self._soofi_hold = self._soofi_buf, "", False
                if held:
                    delta.content = held + (delta.content or "")
                return delta
            if not delta.content:
                return delta
            self._soofi_buf += delta.content
            delta.content = None
            if self._soofi_hold is None:
                s = self._soofi_buf.lstrip()
                if s and not could_start_call(s):
                    delta.content, self._soofi_buf = self._soofi_buf, ""
                    self._soofi_hold = False
                elif len(s) >= max(map(len, _PREFIXES)) or s.startswith("{"):
                    self._soofi_hold = True
            return delta if (delta.content or delta.reasoning or delta.tool_calls) else None

        def finish_streaming(self):
            tail = super().finish_streaming()
            if self._soofi_hold is False or self._soofi_real_calls:
                return tail
            if tail is not None and tail.tool_calls:
                tail.content = self._soofi_buf + (tail.content or "")
                self._soofi_buf = ""
                return tail
            text = self._soofi_buf + ((tail.content or "") if tail is not None else "")
            self._soofi_buf = ""
            m = match_reply(text, self._soofi_tool_list(self._soofi_request))
            if not m:
                if tail is not None:
                    tail.content = text or None
                    return tail
                return DeltaMessage(content=text) if text else None
            content, calls, kind = m
            logger.warning("soofi_qwen3_coder: converted %d streamed %s text call(s): %s",
                           len(calls), kind, ", ".join(n for n, _ in calls))
            return DeltaMessage(
                content=content,
                reasoning=tail.reasoning if tail is not None else None,
                tool_calls=[DeltaToolCall(index=i, id=make_tool_call_id(),
                                          type="function",
                                          function=DeltaFunctionCall(name=n, arguments=_args_json(a)))
                            for i, (n, a) in enumerate(calls)])

    # MAP_REASONING: vLLM gives a tool parser only what follows the reasoning,
    # and a reply whose reasoning never ends never reaches it. These wrappers
    # look at the reasoning for parsers built with this tool parser only.
    def _soofi_reasoning_calls(parser, reasoning, request):
        if (not MAP_REASONING or not isinstance(parser._tool_parser, SoofiQwen3CoderToolParser)
                or getattr(request, "model", None) in RAW_MODELS
                or getattr(request, "tool_choice", None) not in (None, "auto")):
            return None
        calls = match_reasoning(reasoning, parser._tool_parser._soofi_tool_list(request))
        if calls:
            logger.warning("soofi_qwen3_coder: converted %d reasoning call(s) without start: %s",
                           len(calls), ", ".join(n for n, _ in calls))
        return calls

    _delegating_parse = DelegatingParser.parse
    _delegating_parse_delta = DelegatingParser.parse_delta

    def _soofi_parse(self, model_output, request, enable_auto_tools=False, model_output_token_ids=()):
        reasoning, content, tool_calls = _delegating_parse(
            self, model_output, request, enable_auto_tools=enable_auto_tools,
            model_output_token_ids=model_output_token_ids)
        if enable_auto_tools and not tool_calls and not (content or "").strip() and reasoning:
            calls = _soofi_reasoning_calls(self, reasoning, request)
            if calls:
                return reasoning, None, [FunctionCall(name=n, arguments=_args_json(a)) for n, a in calls]
        return reasoning, content, tool_calls

    def _soofi_parse_delta(self, delta_text, delta_token_ids, request, prompt_token_ids=None, *,
                           finished):
        if not isinstance(self._tool_parser, SoofiQwen3CoderToolParser):
            return _delegating_parse_delta(self, delta_text, delta_token_ids, request,
                                           prompt_token_ids, finished=finished)
        self._soofi_text = getattr(self, "_soofi_text", "") + (delta_text or "")
        delta = _delegating_parse_delta(self, delta_text, delta_token_ids, request,
                                        prompt_token_ids, finished=finished)
        if finished and not self._stream_state.reasoning_ended and not self._tool_parser._soofi_real_calls:
            calls = _soofi_reasoning_calls(self, self._soofi_text, request)
            if calls:
                delta = delta or DeltaMessage()
                delta.tool_calls = (delta.tool_calls or []) + [
                    DeltaToolCall(index=i, id=make_tool_call_id(), type="function",
                                  function=DeltaFunctionCall(name=n, arguments=_args_json(a)))
                    for i, (n, a) in enumerate(calls)]
        return delta

    DelegatingParser.parse = _soofi_parse
    DelegatingParser.parse_delta = _soofi_parse_delta
