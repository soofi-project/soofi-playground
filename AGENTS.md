# AGENTS.md

Guidance for coding agents working in this repository.

## What this repo is

A **user-facing serving repo** for the Soofi-S model (Nemotron-H-style hybrid
Mamba-2/MoE, 30B total / 3.5B active). It answers two questions:

1. Pull the published `Soofi-S` from the HF Hub and serve it with **vLLM**.
2. Pull `Soofi-S`, build a **GGUF** or **MLX** quantization locally, and
   serve it with **Ollama**, **llama.cpp** or **oMLX**.

On top of that it runs agents against the model (Hermes Agent, opencode, Pi,
OpenClaw) and eight industrial use cases (`usecases/`).

It versions **recipes and orchestration only — never weights.** Checkpoints and
GGUFs live on the Hub and in `files/`, which is gitignored apart from the
`.modelfile` definitions. Do not commit `*.safetensors`, `*.gguf` or `*.bin`.

The README is the user's runbook and has a "Notes for coding agents" section;
read it first. This file explains *why* things are the way they are.

## Layout

```
docker-compose.yml   entry point only: `include` of the three files below
                     (project_directory ".", so relative paths stay relative
                     to the repo root) + the soofi-net network.
                     docker-compose.override.yml still applies on top
docker/serving.yml   vllm | llama-cpp | ollama (mutually exclusive profiles,
                     .env picks the backend; x-gpu anchor shared here),
                     litellm, open-webui. vllm also writes its output to
                     logs/vllm/vllm.log (ignored; survives recreating the
                     container)
docker/monitoring.yml  profile "monitoring" (opt-in, any backend): prometheus
                     keeps vLLM's/llama.cpp's /metrics, 90 days, on :9090;
                     dcgm-exporter + gpu-procs (GPU metrics, processes) and
                     grafana (:3001)
docker/agents.yml    hermes (profile "agent"), opencode (profile "opencode"),
                     pi (profile "pi"), openclaw (profile "openclaw")
.env.template        the settings template; copied to .env (gitignored), which
                     is the control surface, not the compose file
prometheus/prometheus.yml  scrape config (vLLM, llama.cpp, DCGM, gpu-procs; 15 s)
prometheus/dcgm-counters.csv  dcgm-exporter's field list (default set +
                     profiling counters, throttling, power limit, ECC)
prometheus/gpu_procs.py  stdlib exporter: GPU processes with user (host
                     /etc/passwd), container + Compose project (cgroup id ->
                     Docker socket, read-only GETs); needs pid: host
grafana/             provisioning (datasource, dashboard provider) +
                     dashboards/gpus.json, mounted read-only: UI edits cannot
                     be saved over it, export and replace the file
litellm/config.yaml  OpenAI gateway in front of vLLM / llama.cpp
litellm/soofi_retry.py  LiteLLM callback: an agent reply with neither content
                     nor a tool call is requested again (SOOFI_RETRY_EMPTY,
                     default 2); test_soofi_retry.py tests it in the image
hermes/config.yaml   Hermes Agent provider wiring (tracked; rest of hermes/ ignored)
opencode/            Dockerfile (adds bash/git to the official image) +
                     opencode.jsonc (provider wiring, permissions, plugin) +
                     instructions.md (the two working rules — the WHOLE file
                     is prompt text, comments included) +
                     agent-prompt.md (replaces opencode's base prompt via
                     agent.build.prompt; prompt text too) +
                     plugins/soofi-guard.js (harness workarounds, see below);
                     rest of opencode/ ignored
pi/                  Dockerfile (Pi 1.5.0 on node:24 bookworm-slim) +
                     soofi-pi.sh (entrypoint: links models.json and the guard
                     into Pi's agent dir in the gitignored pi/home, starts Pi
                     on soofi/"Soofi-S (Agent Backend)") + models.json +
                     soofi-pi-guard.ts (soofi-guard's parts 1 and 2 for Pi:
                     persistent cd, echo/repeat brake). Started with
                     scripts/pi.sh (docker compose run --rm; -T without a
                     terminal), not with up — Pi is a TUI
openclaw/            openclaw.json (config SEED) + start.sh (copies the seed
                     to .openclaw/openclaw.json on first start only, then
                     the image's own start: doctor --fix, gateway). Official
                     image pinned; rest of openclaw/ ignored (state, own
                     workspace)
scripts/up_agent.sh  shortcut: MAX_MODEL_LEN/COMPOSE_PROFILES/HERMES_UID+GID
                     for the agent profile, plus mkdir of HERMES_WORKSPACE
scripts/up_opencode.sh  same for the opencode profile, plus mkdir of the two
                     bind-mount targets
scripts/make_de_corpus.py  builds a German perplexity corpus (Wikipedia dump ->
                     train.jsonl for mlx + corpus.txt for gguf); host script,
                     needs the mlx venv's `datasets`. Serves both pipelines,
                     hence scripts/ rather than mlx/ or gguf/
vllm/plugins/        vLLM tool parser soofi_qwen3_coder (qwen3_coder + tool
                     calls the model wrote as JSON text; Terminus-2 replies
                     with SOOFI_MAP_TERMINUS=1; a call whose start the model
                     left out of its reasoning with SOOFI_MAP_REASONING=1;
                     JSON calls with one unpaired ``` with SOOFI_LONE_FENCE=1),
                     mounted at /plugins and selected in .env;
                     test_vllm_parser.sh tests it in the vLLM image
usecases/            eight runnable industrial examples, stdlib Python only,
                     sharing usecases/llm.py; three BPMN cases share
                     process_ir.py (block IR, checker, IR->BPMN compiler,
                     parser, structural validator, relations). All data
                     synthetic; results to files/usecases/.
                     + run_all.sh/summarize.py/probe_thinking.py (repeats)
                     + webui/ (one stdlib server, a tab per case, live trace
                     via the run.py functions' emit hook)
files/               *.modelfile (tracked) + checkpoints and GGUFs (ignored)
gguf/                Dockerfile + convert_quantize.sh + perplexity_compare.sh
                     + sanitize_chat_template.py — CPU-only image
mlx/                 setup_env.sh + mlx_convert.sh + mlx_mixed_quant.py +
                     perplexity_compare.sh + sanitize_config_json.py — host
                     scripts, Apple Silicon only
```

## How it runs

- **Serving is profile-driven.** The three backends each reserve the whole GPU
  and are mutually exclusive: `vllm,litellm` (the default in `.env.template`),
  `cpp,litellm` (the recommended path for smaller GPUs), or `ollama`. Open
  WebUI always runs. Why vLLM and then llama.cpp ahead of Ollama: the tool
  parser, soofi_retry, the agent profiles and monitoring all run on vLLM or
  behind LiteLLM; Ollama is not behind LiteLLM, cannot run the model's Jinja
  template, and needs a GGUF built first, since none is published.
  **Nothing may declare `depends_on: ollama`** — Compose would re-activate that
  profile automatically and put Ollama back on the GPU in vLLM/cpp mode.
- **The agents are additive profiles** (`agent`, `opencode`, `openclaw`; Pi via
  `scripts/pi.sh`), e.g. `COMPOSE_PROFILES=vllm,litellm,agent,opencode`. They
  are clients, not GPU backends, and declare no `depends_on` on `litellm`:
  without `vllm`/`cpp` + `litellm` up they just get connection errors. All of
  them target LiteLLM's backend-neutral `Soofi-S (Agent Backend)` entry, so
  switching vllm <-> cpp needs no agent config change.
- **opencode has no OpenAI-compatible API** — its server speaks its own
  sessions/messages/events REST API — so it can *not* be a
  `litellm/config.yaml` entry and never shows up in Open WebUI's picker. It
  brings its own browser UI (`opencode web`, port 4096). Hermes, by contrast,
  is also reachable as `Soofi-S (Hermes Agent)` through LiteLLM.
- **Agent configs get no Compose substitution.** `hermes/config.yaml`
  (`context_length`) and `opencode/opencode.jsonc` (`limit.context`) must
  mirror `MAX_MODEL_LEN` by hand. opencode's config is reached via
  `OPENCODE_CONFIG`, so neither `$HOME` nor a stray `opencode.json` in the
  workspace can shadow it.
- **`.env` is the control surface**, not the compose file, and it is
  **untracked**: `.env.template` (tracked, defaults for ONE GPU) is copied to
  `.env` (gitignored, this machine's values). A knob change in the repo goes
  into `.env.template`; existing `.env` files pick it up only by hand
  (`diff .env.template .env`). `scripts/up_*.sh` refuse to run without `.env`.
  Add new knobs to `.env.template` with a one-line comment, as an **active**
  assignment. The compose files reference them as plain `${VAR}` with **no
  `:-default` fallback**, so the value lives in one place only. The exception
  is `${HF_API_KEY:-}`, a secret from the shell that must not go into `.env`.
  The two parser knobs (`VLLM_TOOL_CALL_PARSER`, `VLLM_REASONING_PARSER`)
  exist so a *comparison* checkpoint can be served through the same wiring;
  Soofi-S itself always wants `soofi_qwen3_coder`/`qwen3_coder` +
  `nemotron_v3`, and the served model name stays `soofi-s` either way.
- **GGUF:** `docker build -t soofi-gguf-builder gguf/` — the build context is
  `gguf/` (the `COPY` paths are relative to it), so anything that must enter the
  image lives there. Entrypoint `cqu` (= `convert_quantize.sh`), second
  entrypoint `ppl` (= `perplexity_compare.sh`, via `--entrypoint ppl`). Mounts
  `/work/model` (fp16 in) and `/work/gguf` (out). Env:
  `SRC NAME OUT QUANTS OUTTYPE`. The perplexity corpus is deliberately **not**
  in the image — pinning the text is the caller's job, because the text is part
  of the protocol.
- **MLX:** host scripts, no image — Docker on macOS does not expose Metal and
  mlx-lm pulls `mlx` only on Darwin. `mlx/setup_env.sh` is the Dockerfile
  equivalent: creates `.venv`, installs mlx-lm (+ `datasets` for
  `mlx_lm.perplexity`), verifies by touching the Metal device. Idempotent,
  Darwin/arm64-only. `mlx_convert.sh` env:
  `SRC NAME OUT QUANTS METHOD GROUP QMODE SUFFIX HIGH_BITS HIGH`; each `QUANTS`
  entry produces a separate `${NAME}-MLX-<quant>` directory. `METHOD=mixed`
  delegates to `mlx_mixed_quant.py`, which builds a
  `quant_predicate(path, module) -> False | {"bits","group_size"}` and hands it
  to `mlx_lm.convert.convert()` — per-module bit widths exist only in mlx-lm's
  Python API, hence the separate entrypoint. Defaults are `QUANTS=6bit
  METHOD=mixed`: the only build within the error bars on German. `QMODE` other
  than `affine` therefore needs `METHOD=affine` explicitly (the script refuses
  it otherwise), and `bf16`/`fp16` conversions ignore METHOD and SUFFIX.
- **`mlx/sanitize_config_json.py` is called from two places** —
  `mlx_convert.sh` step 3 and `mlx_mixed_quant.py`'s import. It sits next to
  both so Python's "script's own directory on sys.path" rule resolves it. Do
  not move it out of `mlx/`.

## Conventions

- **Language: all repo content in English** (docs, comments, echo output).
- **Secrets:** load from the shell (e.g. a private env file you source);
  never hardcode them and never put them into `.env`. The HF token is read as
  `HF_TOKEN`.
- **Bash scripts:** `set -euo pipefail`, idempotent (skip existing outputs),
  env-var driven with the defaults documented in a header comment block.
- **Bash 3.2 compatibility for `mlx/` and `scripts/`**, because they are host
  scripts and macOS still ships bash 3.2 as `/bin/bash`: no `${var^^}`, no
  associative arrays, and never `[[ cond ]] && VAR=…` at statement level under
  `set -e` (a false condition exits the script). Use `if`/`fi`, and
  `"${arr[@]+"${arr[@]}"}"` to expand possibly-empty arrays under `set -u`.
  Syntax-check against `/bin/bash`, not a Homebrew bash.
- **`--user "$(id -u):$(id -g)"`** on every `docker run` so generated files are
  owned by the host user; create mounted output dirs beforehand.
- **`.env.template` comments are short on purpose**: one line on what a
  setting does. Reasons belong here or in the README.

## Facts worth not re-deriving

### Precision and quantization

- **vLLM serves FP8 by default since 2026-12-02; the GGUF/MLX builds keep
  activations at 16 bit.** `VLLM_QUANTIZATION=fp8_per_channel` converts the
  fp16 weights at load time and quantizes *activations* too (W8A8, per
  channel / per token). Measured against 16 bit on the same vLLM 0.34, DP=2:
  weights 16.9 vs 31.6 GiB per card, decode 237 vs 167 tok/s (1 session)
  and 4,940 vs 3,030-3,230 (64), perplexity +1.7 % German / +1.2 % English
  (paired per token; 16-bit rerun noise ±0.1 %), use cases 342 vs 346 of
  370 (noise). `fp8_per_tensor` crashes with DP > 1: its single activation
  scale meets the all-gather of the DP MoE dispatch, which expects one per
  token (`AssertionError: 1 != 1468` in `_all_gather_single`).
  `--enable-expert-parallel` was slower in both (16 bit 156 tok/s, FP8 216;
  64 sessions no better) — PCIe, no NVLink — so it stays off.
  **One GPU** (2026-12-02, a 96 GB card capped by
  `VLLM_GPU_MEMORY_UTILIZATION`, DP=1): FP8 at 0.47 (~48 GB) loads 30.53 GiB,
  KV 12.65 GiB = 1.60 M tokens, 257 tok/s (1 session; faster than DP=2's
  237, no all-gather) and 2,900 (64), perplexity as with DP=2 (de 3.592 vs
  3.590, en 5.633 vs 5.636). 16 bit at 0.78 (~80 GB): 58.93 GiB, 1.79 M
  tokens, 175 / 1,871 tok/s. At 48 GB `VLLM_MAX_NUM_SEQS=1024` refuses to
  start ("exceeds available Mamba cache blocks (915)"); the template's 256
  works.
  llama.cpp and mlx-lm have no
  activation quantization at all. MLX's `METHOD=mixed` distributes bit widths
  across *weight matrices* only. The three switches (`VLLM_KV_CACHE_DTYPE`,
  `LLAMACPP_CACHE_TYPE`, mlx `--kv-bits`) quantize the **KV cache**. None of
  it is measured for Soofi-S, and the recurrent Mamba-2 path is the
  architecture's most sensitive part — keep the caveat wherever the switches
  are documented.
- **K-quants fall back on this architecture.** Columns are 2688/1856/3712, not
  divisible by 256, so `Q6_K` degrades to `q8_0` (no size win over Q8_0) and
  `Q4_K_M` to `q4_1` (noticeable loss without an imatrix). Hence
  `QUANTS="Q8_0 Q5_K_M"`; `Q5_K_M` ends up at ~6.6 bpw. `llama-imatrix` is not
  built in the image; adding it is a one-word change to the Dockerfile's
  target list.
- **`OUTTYPE=auto`** keeps the source dtype (bf16) to avoid a lossy bf16→f16
  cast before quantization. The intermediate is `${NAME}-base.gguf` regardless.
- **The chat template is sanitized between convert and quantize**
  (`gguf/sanitize_chat_template.py`, step 1.5): the baked system prompt carries
  `€`/`ü` as `\uXXXX` escapes, which llama.cpp's minja rejects (`lexer: unknown
  escape character \u`) and Ollama chokes on too. Runs on the `-base.gguf` so
  every quant inherits it; idempotent; also runs standalone on the host.
- **MLX group size 64 fits** — every tensor column divides by 64. But mlx-lm
  tests `weight.shape[-1] % group_size` against the **global** `GROUP`
  *before* calling the predicate, so a `HIGH_GROUP != GROUP` cannot influence
  which modules are admitted. Harmless while both are 64.
- **`time_step_limit` in the source config can make an MLX build unloadable.**
  Nemotron-H's Mamba-2 mixer has `time_step_limit = (0.0, inf)`. Configs that
  omit the key are fine (mlx-lm defaults it). A config re-saved through
  transformers **5.x** writes it as `[0.0, {"__float__": "Infinity"}]`, a
  sentinel only transformers decodes; transformers 4.x writes a bare
  `Infinity` literal. mlx-lm reads `config.json` with a plain `json.load` and
  hands the raw value to `mx.clip`, which dies with `ValueError: Invalid type
  dict received in array initialization` — at the first generated token, since
  quantizing runs no forward pass. `sanitize_config_json.py` rewrites both
  encodings to `1e38` (numerically identical for a clamp). Keep both branches.
- **`mlx_convert.sh` step 2 copies the source tokenizer files back.**
  `mlx_lm.convert` re-saves the tokenizer through transformers, and v5 writes a
  v4-incompatible one (`tokenizer_class: TokenizersBackend`, no
  `added_tokens_decoder`, no `special_tokens_map.json`). Re-check before
  removing that step.
- **AWQ is impossible on `nemotron_h`.** `mlx_lm.awq` dispatches through
  `AWQ_MODEL_CONFIGS`, which covers only
  llama/mistral/qwen2/qwen3/gemma3(_text)/deepseek_v2, and AWQ needs explicit
  `ScaleConfig` pairs nobody has derived for Mamba-2 mixers. `mlx_convert.sh`
  keeps an explicit `awq)` branch that exits with that reason.
- **Perplexity is comparable only within one tool and one protocol.** Never hold
  `llama-perplexity` numbers against `mlx_lm.perplexity` ones; only each build's
  delta to its own unquantized baseline means anything. Both default corpora are
  English. `mlx_lm.perplexity`'s `--data-path` goes to
  `load_dataset(path, split="train")` with no config name, so hub datasets
  needing one are not addressable — a local dir with `train.jsonl` of
  `{"text": ...}` rows is (that is what `scripts/make_de_corpus.py` builds).
  `mlx_lm.perplexity` concatenates rows raw, with EOS and no chat template, so
  only the total token count matters.
- **4 bit costs German much more than English** (see the README's tables);
  serve bf16 or 6bit-MIX for German-language use.

### vLLM

- **The vLLM image is pinned to v0.34.0** (since 2026-12-02; was v0.26.0).
  v0.28.0 hung indefinitely capturing the `FULL` CUDA graph for this hybrid
  Mamba-2/MoE architecture on Blackwell (sm_120); v0.34.0 captures `FULL` and
  `PIECEWISE` cleanly (46 s, 2x RTX PRO 6000) and runs ~5 % faster than
  v0.26.0 at one and at 64 sessions. v0.34 moved the OpenAI protocol classes
  (`vllm.entrypoints.generate.base.protocol`); `vllm/plugins/` imports either
  location, so v0.26.0 still works with it. v0.34 sizes the KV cache after
  warmup and defaults `gpu_memory_utilization` to 1.0, which `.env.template`
  follows (untested at 1.0; the checks ran at 0.9). Lower it when another
  process allocates on the GPU after vLLM has started, and for vLLM < 0.34,
  where 1.0 leaves no room for CUDA graphs (0.9 was its default).
- **Prefix caching is off by default in vLLM for this hybrid model**;
  `VLLM_PREFIX_CACHING` turns it on (v0.34 caches the Mamba state in mode
  `align`, v0.26 in `all`). It matters a lot for agents, which re-send
  10-50k tokens of context per turn.
- **`VLLM_DP_SIZE` is not one full copy per GPU.** For this MoE model vLLM
  splits the experts across the data-parallel ranks (log: "Detected DP
  deployment with no --enable-expert-parallel. Falling back to
  AllGather+ReduceScatter"); attention and Mamba layers run on every rank.
  At DP=2 a card held 31.6 GiB of the ~59 GiB bf16 weights. One GPU alone
  needs all of it.
- vLLM 0.26 logged `Unexpected gate/up projection names: up_proj, .` for every
  MoE layer: its fused gate/up projection was skipped for this checkpoint's
  tensor naming — a performance matter, not a correctness one. v0.34 no longer
  logs it.
- **`./files:/models:ro` blocks a nested bind mount.** Pointing vllm at a
  checkpoint outside the repo from `docker-compose.override.yml` fails with
  `create mountpoint ... read-only file system` unless the mount point already
  exists: `mkdir -p files/<CheckpointName>` first.
- **llama.cpp's `prompt_tokens` counts only newly evaluated tokens**, not the
  prompt (the rest is a prompt-cache hit), so context use reported by clients
  is not comparable to vLLM's.

### Soofi-S as an agent

- **Soofi-S sometimes leaves the client's tool-calling protocol.** Shapes seen:
  a Terminus-2 block (`analysis`/`plan`/`commands`/`keystrokes`/
  `task_complete`) written as **text**, which a harness reads as the final
  answer; completion signalled by **running** `echo
  COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT`, which a harness reads as "still
  working" (a loop); a tool call written as JSON text; a reply whose tool call
  sits half in the reasoning, leaving content empty; calls to a non-existent
  `finish` tool; `</parameter></function></tool_call>` residue in answers.
  These are the checkpoint's, not the parser's or the gateway's — a control
  model through the identical wiring shows none of them. A harness's large
  context (long system prompt, many tools, long skill text) makes them more
  likely; prompt wording moves runs between the shapes rather than removing
  them.
- **The workarounds are layered:** `soofi_qwen3_coder` converts calls written
  as JSON/Terminus text (server-side, every client); `soofi_retry` re-asks an
  empty reply (gateway, every client); `soofi-guard.js` (opencode) and
  `soofi-pi-guard.ts` (Pi) keep `cd` across calls and refuse echo-as-completion.
  All are workarounds for model behaviour: re-measure without them
  (`SOOFI_GUARD=0`, raw model name `soofi-s-raw`, the `noretry` LiteLLM entry)
  on every new checkpoint.
- **opencode/instructions.md is prompt text byte for byte** — opencode does
  not strip `<!-- -->`. A rationale comment there that spelled out the echo and
  the Terminus schema measurably primed them. Keep the file to the rules;
  rationale goes in `opencode.jsonc`.
- **`opencode run "<prompt>"` wraps the prompt in literal double quotes**
  (any argv element with a space, 1.18.x); interactive use does not. It makes
  the text-action shape more likely; pipe the prompt via stdin in scripts.

### opencode

- **The official opencode image is an Alpine minirootfs with nothing in it**
  — the binary plus `ripgrep`, running as root. No `bash` (which opencode's
  bash tool shells out to), no `git`, no `curl`, no `node`. That is why
  `opencode/Dockerfile` exists. The registry is `ghcr.io/anomalyco/opencode`
  (moved from `sst/opencode`); it also carries 2.x tags, which are not
  `latest`. Language runtimes are the build arg `EXTRA_PACKAGES`, fed from
  `.env`'s `OPENCODE_EXTRA_PACKAGES`: `bash`/`git` are what opencode itself
  needs, a runtime is what the workspace needs.
- **opencode 2.x is a port, not a version bump** (read from the docs, not
  tried): V1 plugins do not run, so `soofi-guard.js` would need a rewrite, and
  `experimental.text.complete` — which the retry and part 3c hang on — has no
  documented replacement; `opencode.jsonc` keys are renamed (`plugin` ->
  `plugins`, `agent.build.prompt` -> `agents.build.system`, `permission` ->
  `permissions`, `provider` -> `providers`, …); `external_directory` is
  allowed by default; and the model sees a different context, so every
  measurement of the workarounds would have to be repeated.
- **`external_directory` ends `opencode run` runs.** The default asks for
  anything outside the session directory and `opencode run` auto-rejects every
  ask. `opencode.jsonc` therefore allows `/workspace/**` and `/tmp/**` and
  leaves `*` at `ask`. The rule is **no sandbox** — the bash tool gates only
  its `workdir` and `cd` targets, absolute paths in arguments are not checked;
  the container's mounts are the boundary. Patterns are evaluated **last match
  wins**, so the broad rule goes first.
- **What opencode's plugin API allows** (1.18.x/1.19.x): `tool.execute.before`
  may mutate `output.args` (used to fill in `workdir`), and **throwing inside
  it becomes a tool error the model sees**, not a crash;
  `client.session.abort()` and `client.session.prompt()` work from a plugin;
  `experimental.text.complete` sees each text part as it finishes. Not
  possible: `chat.params` carries no `toolChoice`, so a harness cannot force a
  tool call. A follow-up prompt sent from `session.idle` loses the race against
  `opencode run` exiting, so the guard sends it from
  `experimental.text.complete`. The plugin client's SDK generation is not
  fixed, so calls are made in both shapes (`{sessionID}` and `{path:{id}}`).
- **opencode's config is found three ways**: `OPENCODE_CONFIG=<file>` (used
  here), a config in the working directory, and
  `$HOME/.config/opencode/opencode.{json,jsonc}`. The model id goes out
  verbatim as the OpenAI `model` field, so `soofi/Soofi-S (Agent Backend)`
  addresses LiteLLM's spaced `model_name` directly.
  `disabled_providers: ["opencode"]` hides the hosted Zen models; the
  `@ai-sdk/openai-compatible` adapter is bundled in the binary.
- **opencode's per-turn overhead is ~7,600 tokens** (~9.8 KB system prompt +
  ten tool schemas). `limit.output` goes out as `max_tokens`, so prompt + that
  must fit `max_model_len` or vLLM answers 400. It is also a reasoning budget:
  raising it does not help a turn that reasons without end.
- **opencode's session store** is `opencode/home/.local/share/opencode/opencode.db`
  (SQLite, tables `session`/`message`/`part`, JSON in `data`), and the server's
  REST API (`GET :4096/session/<id>/message`) shows what went over the wire.
- **`opencode web` logs a harmless traceback at startup** (`spawn xdg-open`
  on Linux) — it wants to open a browser. It binds and serves anyway.

### Hermes Agent

- **`API_SERVER_KEY` under 16 characters makes the api_server silently refuse
  to bind** — only a WARNING in the logs.
- **The mount ends up owned by uid/gid 10000** unless `HERMES_UID`/`HERMES_GID`
  match the host user.
- **Set `context_length` in both places** (`providers.<name>` and `model`):
  some versions read only `model.context_length` and otherwise fall back to
  256,000 tokens, request `max_tokens` up to that, get a 400 from vLLM, and
  mis-report it as "Context length exceeded... Cannot compress further".
  Hermes hard-refuses any context below 64,000.
- **Hermes sends no `max_tokens`** for a custom provider in 0.23;
  `model.max_tokens` is honoured only by older versions.
- **`execute_code` and `tool_search` are off** in `hermes/config.yaml`: with
  them, Soofi-S writes batch scripts that end in the Terminus format, and never
  uses the tool catalog (it writes `todo.txt` instead of using `todo_list`).
- **No web-search tool without a provider key** — Hermes then offers no
  `web_search` schema, and the model may write a search call as plain text.
  Backends: `firecrawl`, `searxng`, `brave-free`, `ddgs`, `exa`, `parallel`,
  `xai` (see the README).
- **Hermes' own `terminal.cwd`** must be set (`/workspace`); unset, its
  terminal starts in `/opt/hermes`, its own code.

### Pi and OpenClaw

- **Both run in containers, never on the host.**
- **soofi-pi-guard is discovered as a symlink in `~/.pi/agent/extensions/`**;
  Pi resolves the extension's `@earendil-works/pi-coding-agent` import itself.
  Pi's `--verbose` does not list extensions; the cheap check is `cd sub` and
  `pwd` in two calls (`/workspace/sub` with the guard, `/workspace` without).
- **OpenClaw's image runs `openclaw doctor --fix` before every gateway start**
  (`/app/docker-entrypoint.mjs`, not switchable) and rewrites the config, so a
  tracked config would change on every start — hence the seed. `$include` is
  no way out: root includes make the config read-only for OpenClaw's own
  writes. A custom entrypoint must still end in
  `node /app/docker-entrypoint.mjs node openclaw.mjs gateway`.
- **OpenClaw's workspace is its private memory**: on first use it writes
  `AGENTS.md`, `SOUL.md`, `USER.md`, … and `git init` into it. Never point
  another agent at it; every agent has its own workspace under its directory.
- OpenClaw's image user is `node` (1000); the service runs as
  `OPENCLAW_UID:GID` with `HOME` moved to the mounted `./openclaw`.
  `gateway.bind: lan` is required behind Docker's port mapping; the port is
  bound to 127.0.0.1.

### LiteLLM gateway

- **`Soofi-S (Agent Backend)` is two deployments under one `model_name`**
  (vLLM and llama.cpp), of which only one is ever up. Plain retries and
  cooldowns are not enough for agent traffic: the next request comes after a
  reasoning turn, when the cooldown has expired. **Health-check routing**
  (`general_settings`) probes both every 30 s with a 1-token request, scoped
  to that group (unscoped it would run a full Hermes turn per probe).
- **`health_check_staleness_threshold` must stay large** (600): the health
  verdict is one entry in the router's 200-item in-memory cache, and with a
  short TTL it gets evicted under traffic and routing falls back to shuffle.
- **Cooldowns are off** (`disable_cooldowns: true`): under heavy load one
  dropped connection put the *live* backend on cooldown and every request got
  429 for 5 s. The remaining gap is the ~30 s after a `litellm` restart.
- **LiteLLM, Hermes, opencode and OpenClaw read their config at startup** —
  restart the container after editing it.
- **Open WebUI's `openai.*` connection settings are `PersistentConfig`**: a
  changed `OPENAI_API_BASE_URL`/`OPENAI_API_KEY` only seeds a *fresh*
  `open-webui-data` volume. That is why Open WebUI talks only to LiteLLM and
  new models appear there through LiteLLM's `/v1/models`.

### Compose and operations

- **Renaming the repo directory orphans the Compose project.** Coming back up
  under the new name means **new** named volumes; copy `open-webui-data`
  across by hand first, or the chat history is silently lost.
- **GPU monitoring costs nothing measurable**, with three quirks of
  dcgm-exporter 4.4.1-4.5.2: (1) it labels every series
  `Hostname=<hostname>`, the container id by default, so each recreate split
  every GPU into a second series — `hostname:` is pinned in Compose, because
  `DCGM_EXPORTER_NO_HOSTNAME=true` did not drop the label; (2)
  `DCGM_FI_DEV_RELIABILITY_VIOLATION` is not microseconds of throttling and is
  left out, `DCGM_FI_DEV_MEMORY_TEMP` reads 0 on RTX PRO 6000; (3) the first
  scrapes after a start lack the profiling metrics. The DCP profiling counters
  block Nsight Compute/Systems GPU metrics: stop the container (or `dcgmi
  profile --pause`) before profiling. vLLM's MFU metrics stay 0 unless vLLM
  runs with `--enable-mfu-metrics` (off here).
- **Agents on a Mac** (README "Agents on a Mac"): LiteLLM's
  `Soofi-S (Agent Backend)` has a third deployment for a server on the host
  (`HOST_LLM_BASE_URL`, `HOST_LLM_MODEL` in `.env`; `extra_hosts:
  host-gateway` for Linux Docker). The health check drops whichever
  deployments are absent. Tested with oMLX on a Mac under Colima (all four
  agents). oMLX may require an API key: `HOST_LLM_API_KEY`. Hermes' image
  limits `write_file` to `HERMES_WRITE_SAFE_ROOT`; `docker/agents.yml` adds
  `/workspace` to it. Colima publishes ports through an `ssh` process; a
  second listener on the same port (an IDE's port forward) shadows it.
- **The opencode chain can be exercised on a Mac, without a GPU**: point
  LiteLLM at a host-side oMLX or mlx-lm server. Under Colima,
  `host.docker.internal` resolves to the Mac — but only from `bash`; busybox
  `sh` has no `/dev/tcp`. Put the test config in `files/` and the mount in
  `docker-compose.override.yml`, both gitignored. oMLX only scans its model
  directories at startup; `POST /admin/api/reload` re-discovers new builds.

## Open items

- **Nothing here has been run against the released Soofi-S checkpoints** — the
  stack was tested end to end on a pre-release checkpoint with the identical
  architecture. The README's "Status" section is the authoritative list; keep
  it honest and update it as things are actually exercised.
- **The Ollama modelfile bakes a system prompt** (`files/soofi-s.modelfile`)
  because Ollama's Go templates cannot run the embedded Jinja one. Its factual
  claims and `num_ctx` should be confirmed against the release model card.
- Untested: the KV-cache switches, MLX `QMODE` values other than `affine`,
  vLLM images newer than v0.34.0.
