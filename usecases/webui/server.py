#!/usr/bin/env python3
"""Web UI for the use cases: one server, one page, one tab per case.

Each tab sends its input to the same functions the CLI scripts use
(extract / ask / agent / ... in each run.py) and streams back, as
Server-Sent Events, everything that happens on the way: the request that
goes to the model, each model turn with its reasoning, token counts and
time, each tool call with its SQL and result, schema validation and retries,
and — when the input was picked from the bundled data set — the comparison
against the gold values.

Usage:
  python3 usecases/webui/server.py            # then open http://127.0.0.1:8765

Standard library only, like the rest of usecases/. The model endpoint comes
from the same env vars as the CLI (BASE_URL, MODEL, ...; see ../llm.py);
THINKING sets only the toggle's initial state, each request picks its own.

Env (beyond llm.py's):
  HOST  default 127.0.0.1   bind address. The UI has no authentication and
                            runs model requests on behalf of whoever opens
                            it; keep it on loopback unless the network is
                            yours.
  PORT  default 8765
  DB    default files/usecases/machine-data-agent/plant.sqlite, seeded on
        startup if missing
  TRIAGE_DB, CATALOG  the fault-triage and parts-procurement data, seeded on
        first use (see those run.py headers)
  METRICS_URL  default "http://localhost:8000/metrics http://localhost:8081/metrics"
        Prometheus endpoints of the serving backend (vLLM's, then llama.cpp's,
        which needs `--metrics`), space-separated; the first one answering
        feeds the header's live strip: running/waiting requests, KV cache use,
        prompt and generation tokens/s, prefix cache hit rate. Empty = off.
        These are the backend's own counters, so they also count other
        clients' traffic. If none answers, oMLX's `/api/status` next to
        BASE_URL is tried (same API key): the tokens/s its dashboard shows
        (session averages of pure prefill and decode), plus the rates of the
        requests finished since the last poll, running/waiting requests,
        prefix cache efficiency and model memory. Those counters move only
        when a request finishes; the live figures (prefill progress and
        speed, decode tokens/s of each running request) come from
        /admin/api/activity, which needs an admin session: the server logs
        in once with API_KEY (oMLX's main key; a sub key cannot) and keeps
        the cookie in memory.
  NVIDIA_SMI   default "nvidia-smi"   command for GPU utilization, memory,
        power and temperature. Only works where the UI runs on the GPU host
        (or e.g. "docker exec soofi-vllm nvidia-smi"); empty = off.
        On macOS the GPU comes from `ioreg` instead (no sudo needed): device
        utilization and GPU-allocated unified memory, against total RAM.
        Power and temperature need powermetrics (sudo) there, so none.
        Plain mlx_lm.server has neither /metrics nor /api/status; with it,
        tokens/s is the per-turn figure in the trace only.
"""

import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
import http.cookiejar
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
UC = os.path.dirname(HERE)
sys.path.insert(0, UC)
import llm  # noqa: E402
import process_ir  # noqa: E402


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, os.path.join(UC, rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mr = _load("uc_maintenance", "maintenance-reports/run.py")
mq = _load("uc_manual", "manual-qa/run.py")
seed = _load("uc_seed", "machine-data-agent/seed_db.py")
ma = _load("uc_agent", "machine-data-agent/run.py")
mpr = _load("uc_review", "process-review/run.py")
mpp = _load("uc_planning", "process-planning/run.py")
mtp = _load("uc_text", "text-to-process/run.py")
mft = _load("uc_triage", "fault-triage-agent/run.py")
mpa = _load("uc_parts", "parts-procurement-agent/run.py")


def _jsonl(path):
    return [json.loads(l) for l in open(path, encoding="utf-8") if l.strip()]


MR_DATA = {r["id"]: r for r in _jsonl(os.path.join(UC, "maintenance-reports/data/reports.jsonl"))}
MQ_DATA = {q["id"]: q for q in _jsonl(os.path.join(UC, "manual-qa/data/questions.jsonl"))}
MA_DATA = {q["id"]: q for q in _jsonl(os.path.join(UC, "machine-data-agent/data/questions.jsonl"))}
MPR_GOLD = {g["id"]: g for g in _jsonl(os.path.join(UC, "process-review/data/defects.jsonl"))}
MPR_XML = {k: open(os.path.join(UC, "process-review/data/processes", g["file"]), encoding="utf-8").read()
           for k, g in MPR_GOLD.items()}
MPP_DATA = {r["id"]: r for r in _jsonl(os.path.join(UC, "process-planning/data/tasks.jsonl"))}
MTP_DATA = {r["id"]: r for r in _jsonl(os.path.join(UC, "text-to-process/data/procedures.jsonl"))}
MFT_DATA = {r["id"]: r for r in _jsonl(os.path.join(UC, "fault-triage-agent/data/cases.jsonl"))}
MPA_DATA = {r["id"]: r for r in _jsonl(os.path.join(UC, "parts-procurement-agent/data/requests.jsonl"))}
MANUAL_PATH = os.path.join(UC, "manual-qa/data/hp250-manual.md")
MANUAL = open(MANUAL_PATH, encoding="utf-8").read()


class Cancelled(Exception):
    """The browser went away; stop making model calls for it."""


def info():
    db = ma.connect()
    schema = ma.tool_get_schema(db, {})
    db.close()
    _, est = mq.build_system_text(MANUAL)
    cat = mpa.load()
    return {
        "model": llm.MODEL, "base_url": llm.BASE_URL, "thinking": llm.THINKING,
        "maintenance": {
            "examples": [{"id": k, "label": v["text"][:90], "text": v["text"]}
                         for k, v in MR_DATA.items()],
            "categories": mr.SCHEMA["properties"]["category"]["enum"],
            "system": mr.SYSTEM,
        },
        "manual": {
            "examples": [{"id": k, "label": v["question"], "text": v["question"],
                          "trap": bool(v.get("not_in_manual"))} for k, v in MQ_DATA.items()],
            "manual": MANUAL, "tokens": est, "name": os.path.basename(MANUAL_PATH),
        },
        "planning": {
            "examples": [{"id": k, "label": "[%s] %s" % (r["product"], r["goal"][:80]), "text": r["goal"],
                          "product": r["product"], "units": r.get("expect", {}).get("units", 1)}
                         for k, r in MPP_DATA.items()],
            "plant": mpp.SCENARIO["plant"], "catalog": mpp.SCENARIO["catalog"],
            "products": mpp.SCENARIO["products"], "system": mpp.system_prompt(mpp.SCENARIO),
        },
        "text": {
            "examples": [{"id": k, "label": r["title"], "text": r["text"]} for k, r in MTP_DATA.items()],
            "system": mtp.SYSTEM,
        },
        "review": {
            "examples": [{"id": k, "label": "%s (%s)" % (g["file"], "%d planted" % len(g["defects"])
                                                           if g["defects"] else "clean"),
                          "text": MPR_XML[k]} for k, g in MPR_GOLD.items()],
            "types": {"structural": mpr.STRUCTURAL, "domain": mpr.DOMAIN},
            "system": mpr.SYSTEM,
        },
        "agent": {
            "examples": [{"id": k, "label": v["question"], "text": v["question"]}
                         for k, v in MA_DATA.items()],
            "schema": schema, "system": ma.SYSTEM, "db": ma.DB,
            "tools": [t["function"]["name"] for t in ma.TOOLS],
        },
        "triage": {
            "examples": [{"id": k, "label": v["report"][:90], "text": v["report"]}
                         for k, v in MFT_DATA.items()],
            "system": mft.SYSTEM, "db": mft.DB,
            "tools": [t["function"]["name"] for t in mft.TOOLS],
        },
        "parts": {
            "examples": [{"id": k, "label": v["request"][:90], "text": v["request"]}
                         for k, v in MPA_DATA.items()],
            "system": mpa.SYSTEM, "catalog": mpa.CATALOG, "today": cat["today"],
            "counts": {k: len(cat[k]) for k in ("parts", "suppliers", "locations")},
            "tools": [t["function"]["name"] for t in mpa.TOOLS],
        },
    }


def health():
    req = urllib.request.Request(llm.BASE_URL + "/models",
                                 headers={"Authorization": "Bearer " + llm.API_KEY})
    try:
        with urllib.request.urlopen(req, timeout=4) as r:
            ids = [m.get("id") for m in json.load(r).get("data", [])]
        return {"ok": True, "models": ids, "model_listed": llm.MODEL in ids}
    except Exception as e:  # noqa: BLE001 — shown in the UI, never raised
        return {"ok": False, "error": str(e)[:300]}


METRICS_URLS = os.environ.get(
    "METRICS_URL", "http://localhost:8000/metrics http://localhost:8081/metrics").split()
NVIDIA_SMI = shlex.split(os.environ.get("NVIDIA_SMI", "nvidia-smi"))
_PROM = re.compile(r"^([a-zA-Z_:][\w:]*)(?:\{[^}]*\})?\s+(\S+)")
# Counters and gauges, summed over label sets (vLLM labels each data-parallel
# engine separately). Names differ between backends and between versions
# (vLLM renamed gpu_cache_usage_perc to kv_cache_usage_perc), hence aliases.
_METRICS = {
    "running": ["vllm:num_requests_running", "llamacpp:requests_processing"],
    "waiting": ["vllm:num_requests_waiting", "llamacpp:requests_deferred"],
    "kv_cache": ["vllm:kv_cache_usage_perc", "vllm:gpu_cache_usage_perc",
                 "llamacpp:kv_cache_usage_ratio"],
    "prompt_total": ["vllm:prompt_tokens_total", "llamacpp:prompt_tokens_total"],
    "gen_total": ["vllm:generation_tokens_total", "llamacpp:tokens_predicted_total"],
    "prefix_queries": ["vllm:prefix_cache_queries_total"],
    "prefix_hits": ["vllm:prefix_cache_hits_total"],
}
_RATES = {"prompt_tps": "prompt_total", "gen_tps": "gen_total",
          "prefix_q": "prefix_queries", "prefix_h": "prefix_hits"}
_gpu_lock = threading.Lock()
_gpu_prev = {}   # url -> (time, sample), for turning counters into rates
_gpu_last = {}   # url -> last computed rates, reused for polls < 1 s apart
_smi_off = False


def _scrape(url):
    with urllib.request.urlopen(url, timeout=1.5) as r:
        text = r.read().decode("utf-8", "replace")
    raw = {}
    for line in text.splitlines():
        m = _PROM.match(line)
        if m:
            try:
                raw[m.group(1)] = raw.get(m.group(1), 0.0) + float(m.group(2))
            except ValueError:
                pass
    out = {}
    for key, names in _METRICS.items():
        for n in names:
            if n in raw:
                out[key] = raw[n]
                break
    if not out:
        raise ValueError("no known serving metrics")
    out["backend"] = "vllm" if any(k.startswith("vllm:") for k in raw) else "llama.cpp"
    if out.get("kv_cache") is not None and out["backend"] == "vllm":
        # A summed percentage over DP engines; report the mean instead.
        engines = sum(1 for l in text.splitlines()
                      if l.startswith(("vllm:kv_cache_usage_perc{", "vllm:gpu_cache_usage_perc{")))
        out["kv_cache"] /= max(1, engines)
    return out


_omlx_jar = http.cookiejar.CookieJar()
_omlx_opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(_omlx_jar))
_omlx_admin = {"ok": None}   # None = not tried, False = login refused


def _omlx_live(root):
    """Running requests from oMLX's admin activity feed, or None."""
    if _omlx_admin["ok"] is False:
        return None

    def get():
        with _omlx_opener.open(root + "/admin/api/activity", timeout=1.5) as r:
            return json.load(r)
    try:
        try:
            if _omlx_admin["ok"] is None:
                raise urllib.error.HTTPError(root, 401, "login", None, None)
            d = get()
        except urllib.error.HTTPError as e:
            if e.code != 401:
                raise
            req = urllib.request.Request(
                root + "/admin/api/login", headers={"Content-Type": "application/json"},
                data=json.dumps({"api_key": llm.API_KEY, "remember": False}).encode())
            try:
                _omlx_opener.open(req, timeout=1.5).close()
            except urllib.error.HTTPError as le:
                if le.code in (400, 401, 403):
                    _omlx_admin["ok"] = False   # wrong or sub key: stop trying
                    return None
                raise
            _omlx_admin["ok"] = True
            d = get()
    except Exception:  # noqa: BLE001 — live figures are optional
        return None
    pre, gen = [], []
    for m in d.get("active_models", {}).get("models", []):
        for p in m.get("prefilling") or []:
            pre.append({"model": m["id"], "processed": p.get("processed"), "total": p.get("total"),
                        "speed": p.get("speed")})
        for g in m.get("generating") or []:
            gen.append({"model": m["id"], "tokens": g.get("generated_tokens"),
                        "tps": g.get("tokens_per_second"), "elapsed": g.get("elapsed_seconds")})
    return {"prefilling": pre, "generating": gen}


def _omlx():
    """oMLX's /api/status (API key, unlike /admin/api/stats which wants a
    login cookie). It carries cumulative token counts and session-average
    prefill/decode rates, updated per finished request; the durations behind
    those averages are recovered as tokens / rate, so their deltas give the
    rate of the requests finished since the previous poll."""
    root = llm.BASE_URL[:-3] if llm.BASE_URL.endswith("/v1") else llm.BASE_URL
    url = root + "/api/status"
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + llm.API_KEY})
    with urllib.request.urlopen(req, timeout=1.5) as r:
        d = json.load(r)
    if "avg_generation_tps" not in d:
        raise ValueError("not oMLX")

    def dur(tok, tps):
        return tok / tps if tps else 0.0
    cur = {"p": d.get("total_prompt_tokens") or 0, "g": d.get("total_completion_tokens") or 0}
    cur["pd"] = dur(cur["p"], d.get("avg_prefill_tps"))
    cur["gd"] = dur(cur["g"], d.get("avg_generation_tps"))
    with _gpu_lock:
        prev = _gpu_prev.get(url)
        last = dict(_gpu_last.get(url, {}))
        if prev is not None:
            if cur["g"] < prev[1]["g"]:      # stats cleared in oMLX
                last = {}
            else:
                if cur["g"] > prev[1]["g"] and cur["gd"] > prev[1]["gd"]:
                    last["gen"] = (cur["g"] - prev[1]["g"]) / (cur["gd"] - prev[1]["gd"])
                if cur["p"] > prev[1]["p"] and cur["pd"] > prev[1]["pd"]:
                    last["prompt"] = (cur["p"] - prev[1]["p"]) / (cur["pd"] - prev[1]["pd"])
        _gpu_prev[url] = (time.time(), cur)
        _gpu_last[url] = last
    return {"url": url, "backend": "oMLX " + str(d.get("version", "")),
            "running": d.get("active_requests"), "waiting": d.get("waiting_requests"),
            "gen_tps": last.get("gen"), "prompt_tps": last.get("prompt"),
            "gen_tps_avg": d.get("avg_generation_tps"), "prompt_tps_avg": d.get("avg_prefill_tps"),
            "prefix_hit": d.get("cache_efficiency") if d.get("total_cached_tokens") else None,
            "model_mem": d.get("model_memory_used"), "model_mem_max": d.get("model_memory_max"),
            "loaded": d.get("loaded_models"), "live": _omlx_live(root)}


def _serving():
    for url in METRICS_URLS:
        try:
            cur = _scrape(url)
        except Exception:  # noqa: BLE001 — try the next backend
            continue
        now = time.time()
        with _gpu_lock:
            prev = _gpu_prev.get(url)
            rates = _gpu_last.get(url, {})
            if prev is None or now - prev[0] >= 1.0:
                if prev is not None:
                    dt = now - prev[0]
                    rates = {k: max(0.0, (cur[c] - prev[1][c]) / dt)
                             for k, c in _RATES.items() if c in cur and c in prev[1]}
                _gpu_prev[url] = (now, cur)
                _gpu_last[url] = rates
        res = {"url": url, "backend": cur["backend"],
               **{k: cur.get(k) for k in ("running", "waiting", "kv_cache")},
               "prompt_tps": rates.get("prompt_tps"), "gen_tps": rates.get("gen_tps")}
        if rates.get("prefix_q"):
            res["prefix_hit"] = rates["prefix_h"] / rates["prefix_q"]
        return res
    try:
        return _omlx()
    except Exception:  # noqa: BLE001 — no oMLX either
        return None


_IOREG = re.compile(r'"(Device Utilization %|In use system memory)"=(\d+)')


def _apple_gpu():
    """Apple Silicon: IOAccelerator's PerformanceStatistics, readable
    without root. Memory is unified, so 'total' is the machine's RAM."""
    try:
        out = subprocess.run(["ioreg", "-r", "-d", "1", "-c", "IOAccelerator"],
                             capture_output=True, text=True, timeout=3, check=True).stdout
        total = int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True,
                                   text=True, timeout=3, check=True).stdout)
        chip = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True,
                              text=True, timeout=3).stdout.strip() or "Apple GPU"
    except Exception:  # noqa: BLE001
        return None
    vals = dict(_IOREG.findall(out))
    if "Device Utilization %" not in vals:
        return None
    mib = 1024 * 1024
    return [{"index": "0", "name": chip + " GPU", "util": float(vals["Device Utilization %"]),
             "mem_used": int(vals.get("In use system memory", 0)) / mib, "mem_total": total / mib,
             "power": None, "temp": None, "unified": True}]


def _gpus():
    global _smi_off
    if sys.platform == "darwin":
        return _apple_gpu()
    if not NVIDIA_SMI or _smi_off:
        return None
    fields = "index,name,utilization.gpu,memory.used,memory.total,power.draw,temperature.gpu"
    try:
        out = subprocess.run(NVIDIA_SMI + ["--query-gpu=" + fields, "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=3, check=True).stdout
    except FileNotFoundError:
        _smi_off = True  # not on this host; stop forking for it every poll
        return None
    except Exception:  # noqa: BLE001 — shown as absent, never raised
        return None

    def num(v):
        try:
            return float(v)
        except ValueError:
            return None  # "[N/A]" on some boards
    gpus = []
    for line in out.strip().splitlines():
        p = [x.strip() for x in line.split(",")]
        if len(p) == 7:
            gpus.append({"index": p[0], "name": p[1], "util": num(p[2]), "mem_used": num(p[3]),
                         "mem_total": num(p[4]), "power": num(p[5]), "temp": num(p[6])})
    return gpus or None


def gpu():
    return {"serving": _serving(), "gpus": _gpus()}


def run_maintenance(body, emit):
    rec, attempts, tokens, err, errors = mr.extract(body["input"], bool(body.get("strict")), emit)
    gold = MR_DATA.get(body.get("example_id") or "", {}).get("gold")
    result = {"record": rec, "attempts": attempts, "tokens": tokens, "error": err}
    if gold and body["input"].strip() == MR_DATA[body["example_id"]]["text"].strip():
        result["gold"] = gold
        result["hits"] = mr.score(rec, gold)
    emit("result", **result)


def run_manual(body, emit):
    manual = body.get("manual") or MANUAL
    system, _ = mq.build_system_text(manual)
    answer, usage = mq.ask(system, body["input"], emit)
    result = {"answer": answer, "cited": sorted(mq.cited(answer)),
              "refused": mq.MARKER in llm.normalize(answer).lower()}
    q = MQ_DATA.get(body.get("example_id") or "")
    if q and not body.get("manual") and body["input"].strip() == q["question"].strip():
        result["hits"] = mq.score(answer, q)
        result["gold"] = ({"not_in_manual": True} if q.get("not_in_manual")
                          else {"expect": q["expect"], "sections": q["sections"]})
    emit("result", **result)


def run_agent(body, emit):
    db = ma.connect(check_same_thread=False)
    try:
        answer, _, stats = ma.agent(db, body["input"], emit=emit)
        result = {"answer": answer, "stats": stats}
        q = MA_DATA.get(body.get("example_id") or "")
        if q and body["input"].strip() == q["question"].strip():
            result["hits"] = ma.score(answer, q, db)
            result["gold"] = [list(db.execute(g["sql"]).fetchone()) for g in q["gold"]]
        emit("result", **result)
    finally:
        db.close()


def run_triage(body, emit):
    db = mft.connect(check_same_thread=False)
    try:
        answer, _, stats = mft.agent(db, body["input"], emit=emit)
        result = {"answer": answer, "stats": stats, "work_orders": stats["work_orders"]}
        case = MFT_DATA.get(body.get("example_id") or "")
        if case and body["input"].strip() == case["report"].strip():
            result["hits"] = mft.score(answer, stats["work_orders"], case["gold"])
            result["gold"] = case["gold"]
        emit("result", **result)
    finally:
        db.close()


def run_parts(body, emit):
    cat = mpa.load()
    answer, _, stats = mpa.agent(cat, body["input"], emit=emit)
    result = {"answer": answer, "stats": stats, "proposal": stats["proposal"]}
    req = MPA_DATA.get(body.get("example_id") or "")
    if req and body["input"].strip() == req["request"].strip():
        gold = mpa.solve(cat, req)
        result["hits"] = mpa.score(answer, stats["proposal"], gold)
        result["gold"] = gold
    emit("result", **result)


def run_review(body, emit):
    result = mpr.review(body["input"], hints=bool(body.get("hints")), emit=emit)
    out = {k: result.get(k) for k in ("process", "summary", "defects", "baseline", "diagram",
                                      "flags", "attempts", "tokens", "error", "hints")}
    gid = body.get("example_id") or ""
    if gid in MPR_GOLD and body["input"].strip() == MPR_XML[gid].strip():
        hits, counts, detail = mpr.score(result, MPR_GOLD[gid])
        golds = MPR_GOLD[gid]["defects"]
        out.update(hits=hits, counts=counts,
                   detail=[{**d, "elements": g["elements"], "description": g["description"]}
                           for d, g in zip(detail, golds)])
    emit("result", **out)


def run_planning(body, emit):
    product = body.get("product") or ""
    if product not in mpp.SCENARIO["products"]:
        raise ValueError("unknown product %r" % product)
    units = max(1, int(body.get("units") or 1))
    # plan() emits its own "result" with the raw return value; the UI gets ours.
    inner = lambda kind, **d: None if kind == "result" else emit(kind, **d)  # noqa: E731
    result = mpp.plan(body["input"], product, emit=inner, units=units)
    bpmn, drawing = mpp.artifacts(result)
    out = {"ir": result["ir"], "findings": result["findings"], "attempts": result["attempts"],
           "attempt_findings": result["attempt_findings"], "tokens": result["tokens"],
           "bpmn": bpmn, "diagram": drawing, "product": product,
           "content": result["content"] if result["ir"] is None else None}
    row = MPP_DATA.get(body.get("example_id") or "")
    if row and body["input"].strip() == row["goal"].strip() and product == row["product"]:
        hits, exps = mpp.score(result, row["expect"])
        out.update(hits=hits, expectations=exps)
    emit("result", **out)


def run_text(body, emit):
    result = mtp.model_process(body["input"], emit=emit)
    out = {"ir": result["ir"], "findings": result["findings"], "attempts": result["attempts"],
           "tokens": result["tokens"], "diagram": result["diagram"],
           "bpmn": process_ir.to_bpmn_xml(result["graph"]) if result.get("graph") else None}
    row = MTP_DATA.get(body.get("example_id") or "")
    if row and body["input"].strip() == row["text"].strip():
        hits, metrics = mtp.score(result["ir"], row, result["findings"])
        out.update(hits=hits, metrics={k: metrics.get(k) for k in (
            "task_recall", "task_precision", "footprint", "footprint_pairs", "gateways",
            "invented_gateways", "alignment", "unmatched_gold", "unmatched_model",
            "footprint_disagreements")}, gold_diagram=mtp.gold_diagram(row))
    emit("result", **out)


RUNNERS = {"maintenance": run_maintenance, "manual": run_manual, "agent": run_agent,
           "review": run_review, "planning": run_planning, "text": run_text,
           "triage": run_triage, "parts": run_parts}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # one terse line per request
        sys.stderr.write("%s %s\n" % (self.command, self.path))

    def _send(self, code, ctype, data):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj, code=200):
        self._send(code, "application/json; charset=utf-8",
                   json.dumps(obj, ensure_ascii=False).encode())

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                self._send(200, "text/html; charset=utf-8", f.read())
        elif path == "/soofi.png":
            with open(os.path.join(HERE, "soofi.png"), "rb") as f:
                self._send(200, "image/png", f.read())
        elif path == "/api/info":
            self._json(info())
        elif path == "/api/health":
            self._json(health())
        elif path == "/api/gpu":
            self._json(gpu())
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        case = self.path.rsplit("/", 1)[-1]
        if not self.path.startswith("/api/run/") or case not in RUNNERS:
            return self._json({"error": "not found"}, 404)
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            if not (body.get("input") or "").strip():
                return self._json({"error": "empty input"}, 400)
        except (ValueError, TypeError):
            return self._json({"error": "bad request"}, 400)

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        lock = threading.Lock()

        def emit(kind, **data):
            line = "data: " + json.dumps({"type": kind, **data}, ensure_ascii=False,
                                         default=str) + "\n\n"
            try:
                with lock:
                    self.wfile.write(line.encode())
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                raise Cancelled() from None

        try:
            emit("start", case=case, thinking=bool(body.get("thinking", llm.THINKING)),
                 model=llm.MODEL)
            with llm.overrides(thinking=bool(body.get("thinking", llm.THINKING))):
                RUNNERS[case](body, emit)
            emit("done")
        except Cancelled:
            sys.stderr.write("  cancelled by client\n")
        except Exception as e:  # noqa: BLE001 — reported into the trace
            try:
                emit("error", message="%s: %s" % (type(e).__name__, e))
            except Cancelled:
                pass


def main():
    if not os.path.exists(ma.DB):
        seed.build(ma.DB)
        print("seeded " + ma.DB)
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8765"))
    srv = ThreadingHTTPServer((host, port), Handler)
    srv.daemon_threads = True
    print("model: %s" % llm.describe())
    print("open:  http://%s:%d" % ("localhost" if host in ("127.0.0.1", "0.0.0.0") else host, port))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
