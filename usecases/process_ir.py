"""Shared process-modelling toolkit for the BPMN use cases.

Standard library only. Used by process-planning/, process-review/ and
text-to-process/, and by the web UI to draw diagrams.

Two representations:

* **IR** — a block-structured process plan as JSON, the format an LLM is
  asked to produce. Same shape as the intermediate representation of a
  production-simulation planning agent, rebuilt here so this repo stays
  self-contained:

      {"id": "...", "name": "...", "root": <step>}
      step = {"kind": "task", "name", "capability", "inputs": {}, "outputs": []}
           | {"kind": "user_task", "name"}
           | {"kind": "sequence", "steps": [step, ...]}
           | {"kind": "parallel", "branches": [step, ...]}        # >= 2
           | {"kind": "choice", "cases": [{"condition": "${...}", "step": step}],
              "default": step | null}

  Block structure makes whole error classes unrepresentable (unconnected
  nodes, unmatched gateways). `check_ir` reports what the shape cannot.

* **Graph** — a BPMN process as nodes and sequence flows, the subset
  start/end event, service/user task, exclusive/parallel gateway (the
  subset the simulation's engine runs). `compile_ir` builds it from IR,
  `parse_bpmn` from BPMN 2.0 XML, `to_bpmn_xml` writes it back, `layout`
  places it for drawing, `check_graph` finds structural defects.

Finding codes. IR: I001 schema, I100-I124 as in `soofi_process.ir.check_ir`
(same numbers, same meaning), plus I130/I131 (a condition or input uses a
variable no earlier task sets — the simulation's prompt states this rule,
its checker does not enforce it) and I140/I141 (capability inputs against
the catalog). Graph: S0xx, defined in `check_graph`; these are this repo's
own codes, not the simulation's S/W codes.
"""

import json
import re
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape, quoteattr

BPMN_NS = "http://www.omg.org/spec/BPMN/20100524/MODEL"
BPMNDI_NS = "http://www.omg.org/spec/BPMN/20100524/DI"
DC_NS = "http://www.omg.org/spec/DD/20100524/DC"
DI_NS = "http://www.omg.org/spec/DD/20100524/DI"
CAMUNDA_NS = "http://camunda.org/schema/1.0/bpmn"

SUBSET = {"startEvent", "endEvent", "serviceTask", "userTask",
          "exclusiveGateway", "parallelGateway"}
TASK_TYPES = {"serviceTask", "userTask"}
GATEWAYS = {"exclusiveGateway", "parallelGateway"}

_CONDITION = re.compile(r"^\$\{.+\}$", re.S)
_VARREF = re.compile(r"\$\{([^}]*)\}")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# Words inside ${...} that are operators or literals, not variables (JUEL).
_JUEL_WORDS = {"and", "or", "not", "eq", "ne", "lt", "gt", "le", "ge", "true",
               "false", "null", "empty", "div", "mod", "instanceof"}


def finding(code, message, where=""):
    return {"code": code, "message": message, "where": where}


# --------------------------------------------------------------------- IR

_FIELDS = {
    "task": ({"kind", "name", "capability"}, {"inputs", "outputs", "id"}),
    "user_task": ({"kind", "name"}, {"id"}),
    "sequence": ({"kind", "steps"}, set()),
    "parallel": ({"kind", "branches"}, set()),
    "choice": ({"kind", "cases"}, {"default"}),
}


def check_schema(ir):
    """Shape errors (I001). An IR with any of these cannot be compiled."""
    out = []
    if not isinstance(ir, dict):
        return [finding("I001", "the plan must be a JSON object")]
    for k in ("id", "root"):
        if k not in ir:
            out.append(finding("I001", "missing top-level field %r" % k))
    extra = set(ir) - {"id", "name", "root"}
    if extra:
        out.append(finding("I001", "unknown top-level field(s) %s" % sorted(extra)))

    def walk(step, path):
        if not isinstance(step, dict):
            out.append(finding("I001", "step is not an object", path))
            return
        kind = step.get("kind")
        if kind not in _FIELDS:
            out.append(finding("I001", "unknown kind %r (allowed: %s)"
                               % (kind, ", ".join(_FIELDS)), path))
            return
        required, optional = _FIELDS[kind]
        for k in sorted(required - set(step)):
            out.append(finding("I001", "%s without %r" % (kind, k), path))
        for k in sorted(set(step) - required - optional):
            out.append(finding("I001", "%s has unknown field %r" % (kind, k), path))
        if kind == "task":
            if not isinstance(step.get("inputs", {}), dict):
                out.append(finding("I001", "task inputs must be an object", path))
            else:
                for k, v in step.get("inputs", {}).items():
                    if isinstance(v, (dict, list)):
                        out.append(finding("I001", "input %r must be a scalar" % k, path))
            outs = step.get("outputs", [])
            if not isinstance(outs, list) or not all(isinstance(o, str) for o in outs):
                out.append(finding("I001", "task outputs must be a list of names", path))
        if kind == "sequence" and isinstance(step.get("steps"), list):
            for i, s in enumerate(step["steps"]):
                walk(s, "%s.steps[%d]" % (path, i))
        elif kind == "sequence" and "steps" in step:
            out.append(finding("I001", "sequence steps must be a list", path))
        if kind == "parallel" and isinstance(step.get("branches"), list):
            for i, s in enumerate(step["branches"]):
                walk(s, "%s.branches[%d]" % (path, i))
        elif kind == "parallel" and "branches" in step:
            out.append(finding("I001", "parallel branches must be a list", path))
        if kind == "choice":
            cases = step.get("cases")
            if isinstance(cases, list):
                for i, c in enumerate(cases):
                    p = "%s.cases[%d]" % (path, i)
                    if not isinstance(c, dict) or set(c) != {"condition", "step"}:
                        out.append(finding("I001", "a case is exactly {\"condition\", \"step\"}; "
                                           "the else-branch goes into the choice's own \"default\" "
                                           "field, not into \"cases\"", p))
                    else:
                        walk(c["step"], p + ".step")
            elif "cases" in step:
                out.append(finding("I001", "choice cases must be a list", path))
            if step.get("default") is not None:
                walk(step["default"], path + ".default")

    if "root" in ir:
        walk(ir["root"], "root")
    return out


def _vars_in(expr):
    names = set()
    for body in _VARREF.findall(str(expr)):
        body = re.sub(r"'[^']*'|\"[^\"]*\"", " ", body)  # drop string literals
        for w in _IDENT.findall(body):
            if w.lower() not in _JUEL_WORDS:
                names.add(w)
    return names


def check_ir(ir, catalog=None):
    """Semantic findings for a schema-valid IR. `catalog` maps capability
    name -> {"inputs": {param: {"required": bool, ...}}, ...}; without it
    capability names and inputs are not checked."""
    out = check_schema(ir)
    if out:
        return out
    seen = set()

    def walk(step, avail, path):
        """Returns the set of variables guaranteed set after `step`."""
        kind = step["kind"]
        if kind in ("task", "user_task") and step.get("id"):
            if step["id"] in seen:
                out.append(finding("I100", "id %r is used twice" % step["id"], path))
            seen.add(step["id"])
        if kind == "task":
            cap = step.get("capability") or ""
            if not cap:
                out.append(finding("I110", "task needs a capability", step["name"]))
            elif catalog is not None and cap not in catalog:
                out.append(finding("I111", "unknown capability %r (available: %s)"
                                   % (cap, ", ".join(sorted(catalog))), step["name"]))
            elif catalog is not None:
                params = catalog[cap].get("inputs", {}) or {}
                for p, spec in params.items():
                    if (spec or {}).get("required", True) and p not in step.get("inputs", {}):
                        out.append(finding("I140", "%s needs input %r" % (cap, p), step["name"]))
                for p in step.get("inputs", {}):
                    if p not in params:
                        out.append(finding("I141", "%s has no input %r (inputs: %s)"
                                           % (cap, p, ", ".join(params) or "none"), step["name"]))
            for p, v in step.get("inputs", {}).items():
                missing = _vars_in(v) - avail
                if missing:
                    out.append(finding("I131", "input %r uses %s, which no earlier task sets"
                                       % (p, ", ".join(sorted(missing))), step["name"]))
            return avail | set(step.get("outputs", []))
        if kind == "user_task":
            return avail
        if kind == "sequence":
            if not step["steps"] and not path.endswith(".default"):
                out.append(finding("I120", "sequence without steps (only a choice's default "
                                   "may be empty, meaning: otherwise do nothing)", path))
            for i, s in enumerate(step["steps"]):
                avail = walk(s, avail, "%s.steps[%d]" % (path, i))
            return avail
        if kind == "parallel":
            if len(step["branches"]) < 2:
                out.append(finding("I121", "parallel needs at least 2 branches", path))
            after = set(avail)
            for i, s in enumerate(step["branches"]):
                after |= walk(s, avail, "%s.branches[%d]" % (path, i))
            return after
        # choice
        cases = step["cases"]
        if not cases:
            out.append(finding("I122", "choice without cases", path))
        elif len(cases) == 1 and step.get("default") is None:
            out.append(finding("I124", "choice with a single case needs a default — "
                               "if the condition is false the process hangs at the gateway", path))
        elif step.get("default") is None:
            out.append(finding("I125", "choice without default — if no condition holds the "
                               "process hangs at the gateway; use {\"kind\": \"sequence\", "
                               "\"steps\": []} as default if nothing should happen", path))
        results = []
        for i, c in enumerate(cases):
            p = "%s.cases[%d]" % (path, i)
            if not _CONDITION.match(str(c["condition"])):
                out.append(finding("I123", "condition %r is not a ${...} expression"
                                   % c["condition"], p))
            missing = _vars_in(c["condition"]) - avail
            if missing:
                out.append(finding("I130", "condition %r uses %s, which no earlier task sets"
                                   % (c["condition"], ", ".join(sorted(missing))), p))
            results.append(walk(c["step"], avail, p + ".step"))
        if step.get("default") is not None:
            results.append(walk(step["default"], avail, path + ".default"))
        else:
            results.append(set(avail))
        return set.intersection(*results) if results else avail

    walk(ir["root"], set(), "root")
    return out


def iter_tasks(ir):
    """All task and user_task steps in document order."""
    def walk(step):
        if step is None:
            return
        k = step.get("kind")
        if k in ("task", "user_task"):
            yield step
        elif k == "sequence":
            for s in step.get("steps", []):
                yield from walk(s)
        elif k == "parallel":
            for s in step.get("branches", []):
                yield from walk(s)
        elif k == "choice":
            for c in step.get("cases", []):
                yield from walk(c.get("step"))
            yield from walk(step.get("default"))
    return list(walk(ir.get("root")))


def relations(ir, key=lambda t: t["name"]):
    """Behavioural relations between every pair of tasks of a block IR, the
    'footprint' of process mining: '->' (a always before b), '<-', '||'
    (concurrent, different parallel branches), '#' (exclusive, different
    choice cases). Returns {(key(a), key(b)): rel} for a != b; tasks with
    equal keys collapse to one entry (last one wins)."""
    paths = []  # (task, [(block_uid, kind, child_index), ...])

    def walk(step, trail):
        k = step.get("kind")
        if k in ("task", "user_task"):
            paths.append((step, trail))
        elif k == "sequence":
            for i, s in enumerate(step["steps"]):
                walk(s, trail + [(id(step), "sequence", i)])
        elif k == "parallel":
            for i, s in enumerate(step["branches"]):
                walk(s, trail + [(id(step), "parallel", i)])
        elif k == "choice":
            for i, c in enumerate(step["cases"]):
                walk(c["step"], trail + [(id(step), "choice", i)])
            if step.get("default") is not None:
                walk(step["default"], trail + [(id(step), "choice", len(step["cases"]))])

    walk(ir["root"], [])
    rel = {}
    for ta, pa in paths:
        for tb, pb in paths:
            if ta is tb:
                continue
            r = None
            for (ua, kind, ia), (ub, _, ib) in zip(pa, pb):
                if ua != ub:
                    break
                if ia != ib:
                    r = {"sequence": "->" if ia < ib else "<-",
                         "parallel": "||", "choice": "#"}[kind]
                    break
            if r:
                rel[(key(ta), key(tb))] = r
    return rel


# ------------------------------------------------------------------ graph

def compile_ir(ir):
    """IR -> graph {"id", "name", "nodes": [...], "flows": [...]}. Each node is
    {"id", "type", "name", ...}; service tasks carry capability/inputs/outputs,
    a choice split carries "default" (flow id) when the IR has a default."""
    nodes, flows = [], []
    counter = {"n": 0}

    def nid(prefix):
        counter["n"] += 1
        return "%s_%d" % (prefix, counter["n"])

    def node(type_, name="", **extra):
        n = {"id": nid({"serviceTask": "Task", "userTask": "UserTask",
                        "exclusiveGateway": "Xor", "parallelGateway": "And",
                        "startEvent": "Start", "endEvent": "End"}[type_]),
             "type": type_, "name": name, **extra}
        nodes.append(n)
        return n["id"]

    def flow(src, dst, condition=None):
        f = {"id": nid("Flow"), "source": src, "target": dst}
        if condition is not None:
            f["condition"] = condition
        flows.append(f)
        return f["id"]

    def build(step):
        k = step["kind"]
        if k == "task":
            i = node("serviceTask", step["name"], capability=step["capability"],
                     inputs=step.get("inputs", {}), outputs=step.get("outputs", []))
            return i, i
        if k == "user_task":
            i = node("userTask", step["name"])
            return i, i
        if k == "sequence":
            first = last = None
            for s in step["steps"]:
                a, b = build(s)
                if last is not None:
                    flow(last, a)
                first = first or a
                last = b
            if first is None:  # empty sequence: pass-through gateway
                first = last = node("parallelGateway")
            return first, last
        if k == "parallel":
            split, join = node("parallelGateway"), None
            ends = []
            for s in step["branches"]:
                a, b = build(s)
                flow(split, a)
                ends.append(b)
            join = node("parallelGateway")
            for b in ends:
                flow(b, join)
            return split, join
        # choice
        split = node("exclusiveGateway", "")
        ends = []
        for c in step["cases"]:
            a, b = build(c["step"])
            flow(split, a, c["condition"])
            ends.append(b)
        dflt = step.get("default")
        empty_default = dflt is not None and dflt.get("kind") == "sequence" and not dflt.get("steps")
        if dflt is not None and not empty_default:
            a, b = build(dflt)
            nodes[[n["id"] for n in nodes].index(split)]["default"] = flow(split, a)
            ends.append(b)
        join = node("exclusiveGateway")
        for b in ends:
            flow(b, join)
        if empty_default:  # "otherwise nothing": default flow straight to the join
            nodes[[n["id"] for n in nodes].index(split)]["default"] = flow(split, join)
        return split, join

    start = node("startEvent", "Start")
    a, b = build(ir["root"])
    flow(start, a)
    end = node("endEvent", "Ende")
    flow(b, end)
    return {"id": ir.get("id", "process"), "name": ir.get("name", ""),
            "nodes": nodes, "flows": flows}


def parse_bpmn(xml_text):
    """BPMN 2.0 XML -> graph (first <process>). Elements outside the subset
    are kept with their real type so check_graph can report them."""
    root = ET.fromstring(xml_text)
    proc = root.find("{%s}process" % BPMN_NS)
    if proc is None:
        raise ValueError("no <bpmn:process> element")
    nodes, flows = [], []
    for el in proc:
        tag = el.tag.split("}")[-1]
        if tag == "sequenceFlow":
            f = {"id": el.get("id"), "source": el.get("sourceRef"), "target": el.get("targetRef")}
            if el.get("name"):
                f["name"] = el.get("name")
            cond = el.find("{%s}conditionExpression" % BPMN_NS)
            if cond is not None and (cond.text or "").strip():
                f["condition"] = cond.text.strip()
            flows.append(f)
        elif tag in ("documentation", "extensionElements", "laneSet", "textAnnotation",
                     "association"):
            continue
        else:
            n = {"id": el.get("id"), "type": tag, "name": el.get("name") or ""}
            if el.get("default"):
                n["default"] = el.get("default")
            topic = el.get("{%s}topic" % CAMUNDA_NS)
            if topic:
                n["capability"] = topic
            doc = el.find("{%s}documentation" % BPMN_NS)
            if doc is not None and (doc.text or "").strip():
                n["documentation"] = doc.text.strip()
            nodes.append(n)
    return {"id": proc.get("id", "process"), "name": proc.get("name", ""),
            "nodes": nodes, "flows": flows}


def _adjacency(graph):
    out = {n["id"]: [] for n in graph["nodes"]}
    inc = {n["id"]: [] for n in graph["nodes"]}
    for f in graph["flows"]:
        if f["source"] in out and f["target"] in inc:
            out[f["source"]].append(f)
            inc[f["target"]].append(f)
    return out, inc


def _reach(start_ids, nxt):
    seen, stack = set(), list(start_ids)
    while stack:
        n = stack.pop()
        if n in seen:
            continue
        seen.add(n)
        stack.extend(nxt(n))
    return seen


def check_graph(graph):
    """Structural defects of a BPMN graph, deterministically.

    S001 element outside the subset        S020 flow to/from an unknown node
    S010 not exactly one start event       S011 no end event
    S030 node not reachable from start     S031 node that cannot reach an end
    S040 task/event with several in- or outgoing flows (needs a gateway)
    S050 XOR split with an outgoing flow that has neither condition nor default
    S051 XOR split without default flow (no path when all conditions are false)
    S060 deadlock: branches of an XOR split meet again at an AND join
    S061 lack of synchronisation: branches of an AND split meet at an XOR join
    """
    out = []
    ids = {n["id"]: n for n in graph["nodes"]}
    for n in graph["nodes"]:
        if n["type"] not in SUBSET:
            out.append(finding("S001", "%s is not in the allowed subset" % n["type"], n["id"]))
    for f in graph["flows"]:
        for end in ("source", "target"):
            if f[end] not in ids:
                out.append(finding("S020", "flow %s has unknown %s %r" % (f["id"], end, f[end]),
                                   f["id"]))
    starts = [n["id"] for n in graph["nodes"] if n["type"] == "startEvent"]
    ends = [n["id"] for n in graph["nodes"] if n["type"] == "endEvent"]
    if len(starts) != 1:
        out.append(finding("S010", "%d start events (expected 1)" % len(starts)))
    if not ends:
        out.append(finding("S011", "no end event"))
    succ, pred = _adjacency(graph)
    fwd = _reach(starts, lambda n: [f["target"] for f in succ.get(n, [])])
    back = _reach(ends, lambda n: [f["source"] for f in pred.get(n, [])])
    for n in graph["nodes"]:
        if starts and n["id"] not in fwd:
            out.append(finding("S030", "%s %r is not reachable from the start"
                               % (n["type"], n["name"] or n["id"]), n["id"]))
        elif ends and n["id"] not in back:
            out.append(finding("S031", "%s %r never reaches an end event"
                               % (n["type"], n["name"] or n["id"]), n["id"]))
        if n["type"] not in GATEWAYS and (len(succ[n["id"]]) > 1 or len(pred[n["id"]]) > 1):
            out.append(finding("S040", "%r has %d incoming / %d outgoing flows; "
                               "splits and joins need a gateway"
                               % (n["name"] or n["id"], len(pred[n["id"]]), len(succ[n["id"]])),
                               n["id"]))
        if n["type"] == "exclusiveGateway" and len(succ[n["id"]]) > 1:
            for f in succ[n["id"]]:
                if "condition" not in f and n.get("default") != f["id"]:
                    out.append(finding("S050", "XOR split %r: flow %s has no condition and is "
                                       "not the default" % (n["name"] or n["id"], f["id"]), n["id"]))
            if not n.get("default"):
                out.append(finding("S051", "XOR split %r has no default flow"
                                   % (n["name"] or n["id"]), n["id"]))
    out.extend(_mismatched_joins(graph, succ, pred))
    return out


def _mismatched_joins(graph, succ, pred):
    """S060/S061: for each join, find the nearest split all its incoming
    branches have in common; a split of the other gateway type is a defect.
    Back edges (loops, e.g. a rework path returning to an XOR join) are left
    out: a loop re-entry is not a branch of an earlier split, and counting it
    made a correct loop after a closed AND block look like S061."""
    out = []
    ids = {n["id"]: n for n in graph["nodes"]}
    _, topo, back = _longest_layers(graph, succ, pred)
    order = {nid: i for i, nid in enumerate(topo)}
    ancestors = {}

    def anc(nid):
        if nid not in ancestors:
            ancestors[nid] = _reach([nid], lambda n: [f["source"] for f in pred.get(n, [])
                                                      if f["id"] not in back])
        return ancestors[nid]

    for n in graph["nodes"]:
        incoming = [f for f in pred[n["id"]] if f["id"] not in back]
        if n["type"] not in GATEWAYS or len(incoming) < 2:
            continue
        sets = [anc(f["source"]) for f in incoming]
        common = set.intersection(*sets) - {n["id"]}
        splits = [c for c in common if ids[c]["type"] in GATEWAYS and len(succ[c]) > 1]
        if not splits:
            continue
        nearest = max(splits, key=lambda c: order.get(c, -1))
        st = ids[nearest]["type"]
        if n["type"] == "parallelGateway" and st == "exclusiveGateway":
            out.append(finding("S060", "deadlock: the AND join %r waits for all branches of "
                               "the XOR split %r, but only one of them runs"
                               % (n["name"] or n["id"], ids[nearest]["name"] or nearest), n["id"]))
        elif n["type"] == "exclusiveGateway" and st == "parallelGateway":
            out.append(finding("S061", "lack of synchronisation: the XOR join %r passes every "
                               "branch of the AND split %r on separately, so what follows "
                               "runs more than once" % (n["name"] or n["id"],
                                                        ids[nearest]["name"] or nearest), n["id"]))
    return out


def _longest_layers(graph, succ, pred):
    """Layer per node = longest path from a source, ignoring back edges.
    Returns (layer dict, nodes in a topological order, back-edge flow ids)."""
    starts = [n["id"] for n in graph["nodes"] if not pred[n["id"]]] or \
        [graph["nodes"][0]["id"]] if graph["nodes"] else []
    # DFS to drop back edges (loops), then Kahn on the remaining DAG.
    color, back = {}, set()

    def dfs(u):
        color[u] = 1
        for f in succ[u]:
            v = f["target"]
            if color.get(v) == 1:
                back.add(f["id"])
            elif v not in color:
                dfs(v)
        color[u] = 2

    for s in starts + [n["id"] for n in graph["nodes"]]:
        if s not in color:
            dfs(s)
    indeg = {n: sum(1 for f in pred[n] if f["id"] not in back) for n in succ}
    queue = [n for n in succ if indeg[n] == 0]
    layer, topo = {n: 0 for n in queue}, []
    while queue:
        u = queue.pop(0)
        topo.append(u)
        for f in succ[u]:
            if f["id"] in back:
                continue
            v = f["target"]
            layer[v] = max(layer.get(v, 0), layer[u] + 1)
            indeg[v] -= 1
            if indeg[v] == 0:
                queue.append(v)
    for n in succ:  # anything left (unreachable cycles) goes last
        if n not in layer:
            layer[n] = max(layer.values() or [0]) + 1
            topo.append(n)
    return layer, topo, back


SIZES = {"serviceTask": (110, 64), "userTask": (110, 64), "startEvent": (36, 36),
         "endEvent": (36, 36), "exclusiveGateway": (46, 46), "parallelGateway": (46, 46)}
_GAP_X, _GAP_Y = 60, 30


def layout(graph):
    """Left-to-right layered layout. Returns {"nodes": {id: {x, y, w, h}},
    "flows": {id: [[x, y], ...]}, "width", "height"}; good enough for
    block-structured processes and readable for small hand-made ones."""
    succ, pred = _adjacency(graph)
    if not graph["nodes"]:
        return {"nodes": {}, "flows": {}, "width": 0, "height": 0}
    layer, topo, _ = _longest_layers(graph, succ, pred)
    columns = {}
    for nid in topo:
        columns.setdefault(layer[nid], []).append(nid)
    # One barycenter pass so branches stay roughly aligned with their split.
    pos = {}
    for col in sorted(columns):
        nodes = columns[col]
        if col > 0:
            def bary(n):
                ps = [pos[f["source"]] for f in pred[n] if f["source"] in pos]
                return sum(ps) / len(ps) if ps else 0
            nodes.sort(key=bary)
        for i, n in enumerate(nodes):
            pos[n] = i - (len(nodes) - 1) / 2.0
    ids = {n["id"]: n for n in graph["nodes"]}
    colw = {c: max(SIZES.get(ids[n]["type"], (110, 64))[0] for n in ns) for c, ns in columns.items()}
    x0, xs = 20, {}
    for c in sorted(columns):
        xs[c] = x0
        x0 += colw[c] + _GAP_X
    row_h = 64 + _GAP_Y
    min_pos = min(pos.values())
    boxes = {}
    for nid, p in pos.items():
        w, h = SIZES.get(ids[nid]["type"], (110, 64))
        cx = xs[layer[nid]] + colw[layer[nid]] / 2.0
        cy = 20 + (p - min_pos) * row_h + 32
        boxes[nid] = {"x": round(cx - w / 2.0), "y": round(cy - h / 2.0), "w": w, "h": h}
    edges = {}
    for f in graph["flows"]:
        a, b = boxes.get(f["source"]), boxes.get(f["target"])
        if not a or not b:
            continue
        sx, sy = a["x"] + a["w"], a["y"] + a["h"] / 2.0
        tx, ty = b["x"], b["y"] + b["h"] / 2.0
        if tx <= sx:  # back edge (loop): route over the top
            top = min(a["y"], b["y"]) - 18
            edges[f["id"]] = [[sx, sy], [sx + 15, sy], [sx + 15, top], [tx - 15, top],
                              [tx - 15, ty], [tx, ty]]
        elif abs(sy - ty) < 1:
            edges[f["id"]] = [[sx, sy], [tx, ty]]
        else:
            mx = sx + (_GAP_X / 2.0 if ids[f["source"]]["type"] not in GATEWAYS else 12)
            if ids[f["source"]]["type"] in GATEWAYS:  # leave the gateway vertically
                gx = a["x"] + a["w"] / 2.0
                edges[f["id"]] = [[gx, a["y"] + (a["h"] if ty > sy else 0)], [gx, ty], [tx, ty]]
            else:
                edges[f["id"]] = [[sx, sy], [mx, sy], [mx, ty], [tx, ty]]
    width = max(b["x"] + b["w"] for b in boxes.values()) + 20
    height = max(b["y"] + b["h"] for b in boxes.values()) + 20
    return {"nodes": boxes, "flows": edges, "width": width, "height": height}


def to_bpmn_xml(graph):
    """Graph -> BPMN 2.0 XML with diagram interchange (opens in the Camunda
    Modeler and bpmn-js). Service tasks become external tasks with the
    capability as topic; a process-level historyTimeToLive keeps CIB seven
    from rejecting the deployment."""
    lay = layout(graph)
    succ, pred = _adjacency(graph)
    pid = re.sub(r"[^A-Za-z0-9_]", "_", graph.get("id") or "process") or "process"
    if not re.match(r"[A-Za-z_]", pid):
        pid = "p_" + pid
    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<bpmn:definitions xmlns:bpmn="%s" xmlns:bpmndi="%s" xmlns:dc="%s" xmlns:di="%s" '
             'xmlns:camunda="%s" id="Definitions_%s" targetNamespace="http://soofi.example/bpmn">'
             % (BPMN_NS, BPMNDI_NS, DC_NS, DI_NS, CAMUNDA_NS, pid),
             '  <bpmn:process id=%s name=%s isExecutable="true" camunda:historyTimeToLive="P30D">'
             % (quoteattr(pid), quoteattr(graph.get("name") or ""))]
    for n in graph["nodes"]:
        attrs = 'id=%s name=%s' % (quoteattr(n["id"]), quoteattr(n.get("name") or ""))
        if n["type"] == "serviceTask":
            attrs += ' camunda:type="external" camunda:topic=%s' % quoteattr(n.get("capability") or "")
        if n.get("default"):
            attrs += ' default=%s' % quoteattr(n["default"])
        inner = []
        if n["type"] == "serviceTask" and (n.get("inputs") or n.get("outputs")):
            inner.append('      <bpmn:documentation>%s</bpmn:documentation>' % escape(json.dumps(
                {"inputs": n.get("inputs", {}), "outputs": n.get("outputs", [])}, ensure_ascii=False)))
        for f in pred[n["id"]]:
            inner.append('      <bpmn:incoming>%s</bpmn:incoming>' % escape(f["id"]))
        for f in succ[n["id"]]:
            inner.append('      <bpmn:outgoing>%s</bpmn:outgoing>' % escape(f["id"]))
        tag = n["type"]
        if inner:
            lines.append('    <bpmn:%s %s>' % (tag, attrs))
            lines.extend(inner)
            lines.append('    </bpmn:%s>' % tag)
        else:
            lines.append('    <bpmn:%s %s/>' % (tag, attrs))
    for f in graph["flows"]:
        attrs = 'id=%s sourceRef=%s targetRef=%s' % (quoteattr(f["id"]), quoteattr(f["source"]),
                                                     quoteattr(f["target"]))
        if f.get("name"):
            attrs += ' name=%s' % quoteattr(f["name"])
        if "condition" in f:
            lines.append('    <bpmn:sequenceFlow %s>' % attrs)
            lines.append('      <bpmn:conditionExpression xsi:type="bpmn:tFormalExpression" '
                         'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">%s'
                         '</bpmn:conditionExpression>' % escape(f["condition"]))
            lines.append('    </bpmn:sequenceFlow>')
        else:
            lines.append('    <bpmn:sequenceFlow %s/>' % attrs)
    lines.append('  </bpmn:process>')
    lines.append('  <bpmndi:BPMNDiagram id="Diagram_%s"><bpmndi:BPMNPlane id="Plane_%s" '
                 'bpmnElement=%s>' % (pid, pid, quoteattr(pid)))
    for nid, b in lay["nodes"].items():
        lines.append('    <bpmndi:BPMNShape id="%s_di" bpmnElement=%s><dc:Bounds x="%d" y="%d" '
                     'width="%d" height="%d"/></bpmndi:BPMNShape>'
                     % (escape(nid), quoteattr(nid), b["x"], b["y"], b["w"], b["h"]))
    for fid, pts in lay["flows"].items():
        wps = "".join('<di:waypoint x="%d" y="%d"/>' % (x, y) for x, y in pts)
        lines.append('    <bpmndi:BPMNEdge id="%s_di" bpmnElement=%s>%s</bpmndi:BPMNEdge>'
                     % (escape(fid), quoteattr(fid), wps))
    lines.append('  </bpmndi:BPMNPlane></bpmndi:BPMNDiagram>')
    lines.append('</bpmn:definitions>')
    return "\n".join(lines) + "\n"


def diagram(graph, findings=()):
    """Everything the web UI needs to draw a graph: nodes with type, name and
    box, flows with waypoints and condition, plus which elements findings
    point at (highlighted red)."""
    lay = layout(graph)
    wheres = {f.get("where") for f in findings if f.get("where")}
    # Graph findings point at element ids, IR findings at task names.
    flagged = sorted({n["id"] for n in graph["nodes"]
                      if n["id"] in wheres or (n.get("name") and n["name"] in wheres)}
                     | {f["id"] for f in graph["flows"] if f["id"] in wheres})
    return {
        "nodes": [{**{k: n.get(k) for k in ("id", "type", "name", "capability")},
                   **lay["nodes"].get(n["id"], {})} for n in graph["nodes"]
                  if n["id"] in lay["nodes"]],
        "flows": [{"id": f["id"], "points": lay["flows"][f["id"]],
                   "condition": f.get("condition"), "name": f.get("name"),
                   "is_default": any(n.get("default") == f["id"] for n in graph["nodes"])}
                  for f in graph["flows"] if f["id"] in lay["flows"]],
        "width": lay["width"], "height": lay["height"], "flagged": flagged,
    }
