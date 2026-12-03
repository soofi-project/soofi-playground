# soofi-playground — run Soofi-S locally

Everything needed to **run the Soofi-S model on your own hardware**: pull the
published fp16 model from the Hugging Face Hub and serve it, or build your
own GGUF/MLX quantization from it first. Then chat with it,
put an agent on top of it, or try the industrial use cases.

| You have | Route | Backend |
|---|---|---|
| An NVIDIA GPU with ≥ 48 GB | Pull fp16, serve it as FP8 → **[Route A](#route-a-serve-the-published-model-with-vllm)** | vLLM |
| A smaller NVIDIA GPU | Pull fp16 → build a GGUF → **[Route B](#route-b-build-a-gguf-for-llamacpp-or-ollama)** | llama.cpp (or Ollama) |
| An Apple Silicon Mac | Pull fp16 → build an MLX quant → **[Route C](#route-c-build-an-mlx-quant-apple-silicon)** | oMLX / mlx-lm |

A chat frontend ([Open WebUI](http://localhost:3000)) sits in front of the
GPU backends, so the UI stays the same whichever one you start.

> **Let your coding agent do it.** Open this repository in Claude Code,
> Codex or a similar agent and say what you want, for example:
>
> - *"Quantize Soofi-S to MLX, 6 bit mixed, and serve it with oMLX."*
> - *"Build a GGUF of Soofi-S and serve it with llama.cpp."*
> - *"Serve Soofi-S with vLLM, with monitoring and opencode."*
> - *"Start the use-case demo UI."*
> - *"Run the maintenance-reports use case against my running model."*
>
> The agent finds the scripts from this README. Before it starts anything it
> should ask you what it cannot know — see
> [Notes for coding agents](#notes-for-coding-agents) at the end.

---

## The published model

[`Soofi-Project-Beta/Soofi-S`](https://huggingface.co/Soofi-Project-Beta/Soofi-S)
on the Hub: the reasoning model in fp16, served with vLLM, and **the source
for your own GGUF/MLX builds**. It is the only published variant; vLLM
converts it to FP8 while loading (`VLLM_QUANTIZATION`, see
[Precision and activations](#precision-and-activations)). During
the beta it lives under the `Soofi-Project-Beta` organization.

Soofi-S is a hybrid Mamba-2/MoE model, 30B parameters in total, 3.5B active
per token. GGUF and MLX builds are not published; you build them from
`Soofi-S` with the scripts here (Routes B and C).

## Requirements

- **Docker** + **Docker Compose** (Routes A and B, and all agents).
- For vLLM / llama.cpp / Ollama: an **NVIDIA GPU** with driver and the
  [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html).
  The backend services reserve all GPUs.
- For Route C: an **Apple Silicon Mac**. The model runs natively there —
  Docker on macOS does not expose Metal. Docker ([Colima](https://github.com/abiosoft/colima)
  or Docker Desktop) is needed only for the agents and Open WebUI, see
  [Agents on a Mac](#agents-on-a-mac).
- The `hf` CLI for downloads:
  `curl -LsSf https://hf.co/cli/install.sh | bash -s`
  (or `pip install -U "huggingface_hub[cli]"`).
- A Hugging Face account with access to `Soofi-Project-Beta` (the model is
  not public during the beta), logged in once with `hf auth login` (or
  export `HF_TOKEN`). Without both, the download fails with 401.

## Setup: your `.env`

All settings live in `.env`, which is not in the repo. Copy the template once:

```bash
cp .env.template .env
```

The defaults are for **one NVIDIA GPU** running vLLM with `Soofi-S`
(`COMPOSE_PROFILES=vllm,litellm`). Every setting is commented there; the ones
you are most likely to touch:

| Setting | What for |
|---|---|
| `COMPOSE_PROFILES` | which backend and which extras start (see below) |
| `VLLM_MODEL` | the checkpoint directory under `files/` (`Soofi-S`) |
| `VLLM_QUANTIZATION` | `fp8_per_channel` (default, half the memory) or empty for 16 bit |
| `VLLM_DP_SIZE` | set to your number of GPUs (data parallel: attention runs on each GPU, the MoE experts are split across them) |
| `GGUF_FILE`, `LLAMACPP_NGL` | which GGUF llama.cpp serves, and how many layers go on the GPU |
| `MAX_MODEL_LEN` | context length; the agents need ≥ 64000 (default 131072) |

**Profiles.** Pick exactly **one backend** — each takes the whole GPU — and
add any extras:

| Profile | What it starts |
|---|---|
| `vllm,litellm` | vLLM + the LiteLLM gateway (default) |
| `cpp,litellm` | llama.cpp + the LiteLLM gateway, for a self-built GGUF |
| `ollama` | Ollama with the same GGUF (no tool calling, see [below](#ollama-or-llamacpp)) |
| `monitoring` | Prometheus + Grafana (GPU and vLLM metrics) |
| `agent` | Hermes Agent |
| `opencode` | opencode, a coding agent with a web UI |
| `openclaw` | OpenClaw, an assistant with a web UI |

For example `COMPOSE_PROFILES=vllm,litellm,monitoring,opencode`. Pi, a
terminal coding agent, is started on demand with `scripts/pi.sh` instead.
Open WebUI always runs.

After a `git pull`, `diff .env.template .env` shows settings added since.

---

## Route A: serve the published model with vLLM

```bash
hf download Soofi-Project-Beta/Soofi-S --local-dir files/Soofi-S
docker compose up -d
```

The first start takes a few minutes (loading weights, compiling CUDA graphs).
Follow it with `docker compose logs -f vllm`.

- **Open WebUI**: http://localhost:3000 (no login — local use only)
- **OpenAI-compatible API**: http://localhost:8000/v1 (vLLM directly) or
  http://localhost:4000/v1 (through the LiteLLM gateway)
- **vLLM log**: `logs/vllm/vllm.log`, kept across container restarts

The served model name is always `soofi-s`, whatever checkpoint `VLLM_MODEL`
points at:

```bash
curl http://localhost:8000/v1/chat/completions -H 'Content-Type: application/json' -d '{
  "model": "soofi-s",
  "messages": [{"role": "user", "content": "Erklär KI-Souveränität in einem Satz."}]
}'
```

Through LiteLLM (port 4000) and in Open WebUI the model is called
`Soofi-S (vLLM)`. Stop everything with `docker compose down`.

The vLLM service already passes what the model needs: `--trust-remote-code`,
`--enable-auto-tool-choice`, the tool-call parser (`soofi_qwen3_coder`, vLLM's
`qwen3_coder` plus repairs for Soofi-S, in `vllm/plugins/`) and the reasoning
parser `nemotron_v3`, which moves the model's thinking into
`reasoning_content`. The vLLM image is pinned (`VLLM_IMAGE`) because newer
images hang at startup with this model on Blackwell GPUs.

### Monitoring (optional)

Add `monitoring` to the profiles:

```bash
COMPOSE_PROFILES=vllm,litellm,monitoring docker compose up -d
```

- **Grafana**: http://localhost:3001 — dashboard "Soofi-S: GPUs and vLLM":
  per-GPU utilization, memory, power, temperature and throttling, the
  processes on each GPU, and vLLM's throughput, queue, cache use and latency.
  Viewing needs no login; editing as `admin` / `GRAFANA_ADMIN_PASSWORD`.
- **Prometheus**: http://localhost:9090, 90 days of history.

It works next to llama.cpp too; the vLLM panels then stay empty. The
exporters only read the GPUs and cost no measurable throughput.

---

## Agents on top of Soofi-S (optional)

All agents reach Soofi-S through the LiteLLM gateway under the model name
`Soofi-S (Agent Backend)`, which routes to whichever backend is running — so
each works with `vllm`, with `cpp` and with a model server on a Mac host
([below](#agents-on-a-mac)) without config changes. Each agent runs
in its own container and works only in its own workspace directory
(gitignored), never on this repo.

Two things apply to all of them:

- **Context length**: keep `MAX_MODEL_LEN` at ≥ 64000 (the default 131072
  is fine). The agents' configs (`hermes/config.yaml`,
  `opencode/opencode.jsonc`) carry the same value; change them together.
- **They execute commands.** The web UIs are bound to `127.0.0.1` only. Do
  not expose them.

Soofi-S sometimes ends an agent turn in a way the agent framework does not
expect (announcing completion with a shell command, or writing a tool call as
text). The tool-call parser, the gateway and the guard plugins for opencode
and Pi catch these cases; nothing needs to be configured for that.

### Agents on a Mac

On a Mac the model runs natively (Route C) and only the agents, LiteLLM and
Open WebUI run in Docker — Colima or Docker Desktop, no GPU needed in the
containers. LiteLLM reaches the host server under `host.docker.internal`.

1. Serve your MLX build on the host, on port 10240. With mlx-lm, from the
   repo root:
   ```bash
   .venv/bin/mlx_lm.server --model files/Soofi-S-MLX-6bit-MIX --port 10240
   ```
   With oMLX, set its port to 10240 (or change `HOST_LLM_BASE_URL`).
2. In `.env`, set `HOST_LLM_MODEL` to the id the server expects:
   `openai/Soofi-S-MLX-6bit-MIX` for oMLX (the directory name),
   `openai/files/Soofi-S-MLX-6bit-MIX` for mlx_lm.server (its `--model`).
   If the server requires an API key (oMLX can), put it in
   `HOST_LLM_API_KEY`. The agents expect a context of 131072 tokens
   (≥ 64000); the server and the Mac's memory have to allow that.
3. Start the stack without a GPU backend, e.g. with Hermes:
   ```bash
   COMPOSE_PROFILES=litellm,agent scripts/up_agent.sh
   ```
   The same works for `opencode` (`COMPOSE_PROFILES=litellm,opencode
   scripts/up_opencode.sh`), `openclaw` and `scripts/pi.sh`.

In Open WebUI the model appears as `Soofi-S (Host)`. LiteLLM probes its
backends every 30 s; in the first half minute after it starts, an agent
request may still fail on one of the absent GPU backends (it is retried).
Variables exported in your shell (`COMPOSE_PROFILES`, `*_UID`, ...) take
precedence over `.env`. If a page on `localhost` shows something other than
expected, check for a second listener on the port, such as an IDE's port
forward (`lsof -nP -iTCP:4000 -sTCP:LISTEN`).

### Hermes Agent

[Hermes Agent](https://github.com/NousResearch/hermes-agent), profile `agent`:

```bash
scripts/up_agent.sh                                  # vllm,litellm,agent
COMPOSE_PROFILES=cpp,litellm,agent scripts/up_agent.sh   # with llama.cpp
```

The script sets your user id (so `./hermes` stays yours), creates the
workspace and runs `docker compose up -d`; extra arguments are passed on.

- In **Open WebUI**, pick `Soofi-S (Hermes Agent)` to chat with the agent,
  or `Soofi-S (vLLM)` for the plain model.
- **Hermes' own API**: http://localhost:8642 (`curl localhost:8642/health`)
- **Dashboard** (with `HERMES_DASHBOARD=1`): http://localhost:9119
- **Workspace**: `HERMES_WORKSPACE`, default `./hermes/workspace`
- `HERMES_API_KEY` must be at least 16 characters, or the API silently does
  not start.

**Web search** is off until you configure a provider: add a key to
`hermes/.env` and `docker restart soofi-hermes`. `FIRECRAWL_API_KEY` gives
search and page extraction; `BRAVE_SEARCH_API_KEY`, `SEARXNG_URL`,
`EXA_API_KEY`, `PARALLEL_API_KEY` and `XAI_API_KEY` work too (see Hermes'
[integration docs](https://hermes-agent.nousresearch.com/docs/integrations/)).
Without one, the model may write a search call as plain text instead.

### opencode

[opencode](https://opencode.ai), a coding agent, profile `opencode`:

```bash
scripts/up_opencode.sh                               # vllm,litellm,opencode
```

- **Browser UI**: http://localhost:4096. Set `OPENCODE_SERVER_PASSWORD` in
  `.env` to require a login (user `opencode`).
- **TUI**: `docker compose exec -it opencode opencode attach`
- **One-shot**: `docker compose exec opencode opencode run "summarise this repo"`
- **Workspace**: `OPENCODE_WORKSPACE`, default `./opencode/workspace`. Point
  it at a real project to work on one.

The image adds `bash`, `git` and the packages in `OPENCODE_EXTRA_PACKAGES`
(default `python3 py3-pip`, so the agent can run what it writes) to the
official one; rebuild after changing them with `docker compose build
opencode`. opencode has no OpenAI-compatible API, so it does not appear in
Open WebUI. `opencode/plugins/soofi-guard.js` adapts the harness to Soofi-S;
`SOOFI_GUARD=0` turns it off.

### Pi

Pi, a terminal coding agent. vLLM or llama.cpp plus `litellm` must be
running:

```bash
scripts/pi.sh                         # interactive
scripts/pi.sh -p "list the files"     # one prompt, print the answer, exit
```

The image is built on first use. Workspace: `PI_WORKSPACE`, default
`./pi/workspace`. `pi/soofi-pi-guard.ts` is Pi's counterpart of soofi-guard;
`SOOFI_GUARD=0 scripts/pi.sh` turns it off.

### OpenClaw

OpenClaw, an always-on assistant with its own web UI, profile `openclaw`:

```bash
COMPOSE_PROFILES=vllm,litellm,openclaw docker compose up -d
```

- **Control UI**: http://localhost:18789, log in with
  `OPENCLAW_GATEWAY_TOKEN` from `.env` (change it from the default).
- **From the shell**: `docker compose exec openclaw node openclaw.mjs agent
  --agent main --message "..."`

`openclaw/openclaw.json` is only a **seed**: OpenClaw rewrites its config on
every start, so the file is copied to `openclaw/.openclaw/openclaw.json` once.
Change settings with `docker compose exec openclaw node openclaw.mjs config
set <key> <value>`. Its workspace `openclaw/workspace/` holds OpenClaw's own
memory files — do not point another agent at it.

---

## Route B: build a GGUF for llama.cpp or Ollama

Conversion and quantization run on the **CPU** in a Docker image; the GPU is
only needed to serve. Plan for ~90 GB of free disk beyond the download: the
unquantized intermediate is ~63 GB, `Q5_K_M` ~25 GB.

```bash
hf download Soofi-Project-Beta/Soofi-S --local-dir files/Soofi-S
docker build -t soofi-gguf-builder gguf/

docker run --rm \
  --user "$(id -u):$(id -g)" \
  -v "$PWD/files/Soofi-S:/work/model" \
  -v "$PWD/files:/work/gguf" \
  -e NAME=soofi-s \
  -e QUANTS="Q5_K_M" \
  soofi-gguf-builder
```

This writes `files/soofi-s-base.gguf` (the unquantized intermediate, needed
to measure quality) and `files/soofi-s-Q5_K_M.gguf`. Add `Q8_0` to `QUANTS`
if you have the memory. Re-running skips files that already exist. All
settings are in the header of `gguf/convert_quantize.sh`.

**Which quant:**

| Quant | Size | When |
|---|---:|---|
| **`Q5_K_M`** | ~25 GB | **recommended** — quality within measurement noise of the original |
| `Q8_0` | ~32 GB | if it fits; no measurable gain over `Q5_K_M` |

Why there is no Q6 or Q4: K-quants need tensor columns divisible by 256,
and this architecture's are not, so llama.cpp falls back to other types.
`Q6_K` becomes `q8_0` (as large as `Q8_0`, no benefit), `Q4_K_M` becomes
`q4_1` (noticeable loss without an importance matrix). `Q5_K_M` ends up at
~6.6 bits per weight — effectively the GGUF counterpart of the MLX 6-bit
mixed build.

### Serve it with llama.cpp (recommended)

Set `COMPOSE_PROFILES=cpp,litellm` and `GGUF_FILE=soofi-s-Q5_K_M.gguf` in
`.env`. If the file plus context does not fit in VRAM, lower `LLAMACPP_NGL`
(layers on the GPU; e.g. `8` for a 12 GB card) and the rest runs on the CPU.

```bash
docker compose down              # free the GPU if another backend runs
docker compose up -d
```

- **API**: http://localhost:8081/v1 (llama.cpp directly) or
  http://localhost:4000/v1 with model `Soofi-S (Llama.cpp)`
- **Open WebUI**: http://localhost:3000

### Or with Ollama

```bash
docker compose down
COMPOSE_PROFILES=ollama docker compose up -d
docker compose exec ollama ollama create soofi-s -f /files/soofi-s.modelfile
docker compose exec ollama ollama run soofi-s
```

`files/soofi-s.modelfile` expects `soofi-s-Q5_K_M.gguf`; edit its `FROM`
line for another quant.

### Ollama or llama.cpp?

Take **llama.cpp**. It runs the model's own chat template (`--jinja`), so
thinking on/off, the reasoning split into `reasoning_content` and tool calling
work as intended, and it sits behind the LiteLLM gateway, so the agents and
monitoring work with it. Ollama cannot run that template; the modelfile is a
plain approximation with the system prompt baked in, there is no tool calling
in the model's format, and Ollama is not behind the gateway. If an Ollama
answer ends up entirely inside the "Thinking" block, turn reasoning off for
the model in Open WebUI or send `"think": false` to `/api/chat`.

---

## Route C: build an MLX quant (Apple Silicon)

Host scripts, no Docker. `mlx/setup_env.sh` creates `.venv` with mlx-lm and
checks that Metal works.

```bash
hf download Soofi-Project-Beta/Soofi-S --local-dir files/Soofi-S
mlx/setup_env.sh
SRC=files/Soofi-S PATH="$PWD/.venv/bin:$PATH" mlx/mlx_convert.sh
# -> files/Soofi-S-MLX-6bit-MIX
```

The defaults build the recommended 6bit-MIX. Other builds:
`QUANTS=4bit` for 4bit-MIX, `QUANTS="6bit 8bit" METHOD=affine` for plain
uniform ones.

`METHOD=mixed` keeps the small, quantization-sensitive modules (embeddings,
output head, Mamba-2 projections, attention) at 8 bit and quantizes only the
MoE experts — 94.5 % of the parameters — to the chosen width. Re-running is
idempotent. All settings (`SRC`, `NAME`, `OUT`, `QUANTS`, `METHOD`,
`HIGH_BITS`, `GROUP`, `QMODE`, …) are in the header of `mlx/mlx_convert.sh`.

**Which build:**

| Build | Size | Unified memory | When |
|---|---:|---:|---|
| **6bit-MIX** | 24.3 GB | ≥ 48 GB | **recommended** — indistinguishable from the original, in English and German |
| 4bit-MIX | 17.4 GB | 32 GB | when 6 bit does not fit; small loss in English, clearly more in German |
| 8bit | 31.3 GB | ≥ 64 GB | no measurable gain over 6bit-MIX |

The numbers behind this are in
[Quantization quality](#quantization-quality). Avoid plain (unmixed) 4bit.

### Serve it

With **[oMLX](https://omlx.ai)** ([jundot/omlx](https://github.com/jundot/omlx)),
a native Apple Silicon server in the macOS menu bar with continuous batching
and an SSD-backed KV cache, OpenAI- and Anthropic-compatible: point it at the
directory that contains `Soofi-S-MLX-6bit-MIX`. Or with plain mlx-lm:

```bash
.venv/bin/mlx_lm.server --model files/Soofi-S-MLX-6bit-MIX --port 8080
.venv/bin/mlx_lm.generate --model files/Soofi-S-MLX-6bit-MIX --prompt "Hallo"
```

---

## Industrial use cases

[`usecases/`](usecases/README.md) has eight small examples, standard-library
Python with synthetic data and a scored question set each:

| Use case | What it shows |
|---|---|
| `maintenance-reports/` | free-text shift-log entry → validated JSON record |
| `manual-qa/` | questions answered from a whole manual in context, with citations |
| `machine-data-agent/` | tool-calling agent that answers with its own SQL |
| `fault-triage-agent/` | alarm report → work order, over typed tools |
| `parts-procurement-agent/` | spare-parts request under deadline and budget → purchase proposal |
| `process-planning/` | production order → checked process plan, compiled to BPMN |
| `text-to-process/` | written procedure → process model, scored against a reference |
| `process-review/` | BPMN model → explanation and defects |

With any backend from Route A or B running:

```bash
python3 usecases/webui/server.py                      # all cases in one UI: http://localhost:8765
python3 usecases/maintenance-reports/run.py           # or one case on the command line
```

Against an MLX build on a Mac, no Docker stack needed:

```bash
.venv/bin/mlx_lm.server --model files/Soofi-S-MLX-6bit-MIX --port 10240 &
export BASE_URL=http://localhost:10240/v1 MODEL=files/Soofi-S-MLX-6bit-MIX
python3 usecases/webui/server.py
```

The [use-case README](usecases/README.md) explains each case, the settings
(`BASE_URL`, `MODEL`, `THINKING`, …) and how to swap in your own data.

---

## Quantization quality

Both quantization paths ship a perplexity comparison that scores every build
**and** its unquantized source under one protocol and prints a Markdown table:

```bash
# MLX
SRC=files/Soofi-S mlx/perplexity_compare.sh

# GGUF — wikitext-2's test split is the conventional corpus
curl -LO https://huggingface.co/datasets/ggml-org/ci/resolve/main/wikitext-2-raw-v1.zip
unzip wikitext-2-raw-v1.zip
docker run --rm --user "$(id -u):$(id -g)" --entrypoint ppl \
  -v "$PWD/files:/work/gguf" \
  -v "$PWD/wikitext-2-raw/wiki.test.raw:/work/corpus.txt:ro" \
  -e NAME=soofi-s -e QUANTS="Q8_0 Q5_K_M" \
  soofi-gguf-builder
```

Results are cached next to the builds, keyed by the protocol, so a re-run is
free and a changed protocol re-measures. A full sweep takes tens of minutes
to hours.

### Results

Measured on Soofi-S before release (same architecture and weights format as
`Soofi-S`). Lower is better; only the **delta to the unquantized
source** matters.

**MLX**, 1024 samples × 512 tokens, seed 123. English is mlx-lm's default
corpus (`allenai/tulu-3-sft-mixture`), German a German Wikipedia corpus (see
below):

| Build | Size | bpw | English | Δ | German | Δ |
|---|---:|---:|---:|---:|---:|---:|
| bf16 (source) | 58.8 GB | 16 | 4.606 ± 0.022 | — | 5.359 ± 0.020 | — |
| 4bit | 16.6 GB | 4.503 | 4.785 | +3.9 % | 5.960 | +11.2 % |
| 4bit-MIX | 17.4 GB | 4.723 | 4.660 | +1.2 % | 5.601 | +4.5 % |
| 6bit | 23.9 GB | 6.503 | 4.626 | +0.4 % | 5.406 | +0.9 % |
| **6bit-MIX** | **24.3 GB** | **6.613** | **4.607** | **+0.0 %** | **5.374** | **+0.3 %** |
| 8bit | 31.3 GB | 8.502 | 4.604 | −0.0 % | 5.359 | +0.0 % |

Two readings. **4 bit costs German about three times what it costs English**,
and the mixed build recovers only part of it — for a German-language
deployment 4bit-MIX is "less bad", not "safe". **From 6bit-MIX upward every
build is within the error bars of the source** on both corpora; that is why
6bit-MIX is the recommendation.

**GGUF**, `llama-perplexity` on wikitext-2 (200 chunks):

| Build | Perplexity | Δ |
|---|---:|---:|
| base (bf16) | 6.2802 | — |
| Q8_0 | 6.2771 | −0.0031 |
| **Q5_K_M** | **6.2991** | **+0.0189** |

Both quants are within noise of the source.

### Reading the numbers

1. **Only the delta to the source counts**, not the absolute value.
2. **Never compare across tools or corpora.** `llama-perplexity` and
   `mlx_lm.perplexity` count differently, and English and German text
   tokenize differently.
3. **Watch the error bars.** A difference smaller than `±` has not been
   shown; the error shrinks with 1/√N, so a handful of samples is far too
   coarse.

### Measuring in German

Both default corpora are English. `scripts/make_de_corpus.py` builds a
German one from the Wikipedia dump (body text only, without literature
lists, web links and categories), in both formats at once — `train.jsonl`
for MLX and `corpus.txt` for GGUF:

```bash
.venv/bin/python scripts/make_de_corpus.py      # -> files/de-corpus/
SRC=files/Soofi-S DATA=files/de-corpus mlx/perplexity_compare.sh
```

For GGUF, mount `files/de-corpus/corpus.txt` as `/work/corpus.txt` in the
command above. A new corpus re-measures every build, the source included.
Settings: `ARTICLES`, `MIN_CHARS`, `SEED`, `OUT`.

---

## Precision and activations

The published model is fp16. **vLLM converts it to FP8 while loading**
(`VLLM_QUANTIZATION=fp8_per_channel`, the default): FP8 weights *and* FP8
activations, scaled per channel and per token. Empty serves it in 16 bit.
Measured on a pre-release checkpoint with the identical architecture, vLLM
0.34, two GPUs:

| | 16 bit | FP8 |
|---|---|---|
| weights per GPU (experts split over 2) | 31.6 GiB | 16.9 GiB |
| KV cache per GPU | 7.0 M tokens | 9.0 M tokens |
| decode, 1 session / 64 sessions | 167 / 3,030-3,230 tok/s | 237 / 4,940 tok/s |
| perplexity, German Wikipedia | baseline | +1.7 % |
| perplexity, English (wikitext-2) | baseline | +1.2 % |
| [use cases](#industrial-use-cases), 8 cases x 5 runs | 346/370 | 342/370 |

On **one GPU** (a larger card capped with `VLLM_GPU_MEMORY_UTILIZATION`,
`VLLM_MAX_NUM_SEQS=256`): FP8 at 48 GB holds 30.5 GiB of weights and a KV
cache of 1.6 M tokens (12 full 131k contexts), decode 257 tok/s with one
session and 2,900 with 64; 16 bit at 80 GB holds 58.9 GiB of weights and
1.8 M tokens, 175 / 1,870 tok/s. The perplexity of FP8 on one GPU matches
the two-GPU run.

The perplexity cost is small but real (well outside the run-to-run noise
of ±0.1 %); the use-case difference is within noise. `fp8_per_tensor`
crashes with more than one GPU in vLLM 0.34; `fp8_per_channel` does not.

**The GGUF and MLX builds quantize weights only**; activations run in 16
bit — llama.cpp and mlx-lm have no activation quantization at all, and
`METHOD=mixed` only distributes bit widths across weight matrices.

What you can lower is the **KV cache**, where memory goes at long context.
All switches are off by default:

| Backend | Setting | Default | Opt-in |
|---|---|---|---|
| vLLM | `VLLM_KV_CACHE_DTYPE` in `.env` | `auto` | `fp8` |
| llama.cpp | `LLAMACPP_CACHE_TYPE` in `.env` | `f16` | `q8_0` |
| mlx-lm / oMLX | `--kv-bits` at serve time | unset | `8` |

> **Not measured for Soofi-S.** The recurrent Mamba-2 path is the most
> quantization-sensitive part of the architecture — errors accumulate along
> the sequence. Evaluate a reduced KV cache on your own workload before
> relying on it.

---

## What lives where

| Path | Contents |
|---|---|
| `docker-compose.yml`, `docker/*.yml` | the services: backends + gateway + Open WebUI, monitoring, agents |
| `.env.template` → `.env` | all settings (`.env` is yours, not versioned) |
| `litellm/` | gateway routing and its retry callback |
| `vllm/plugins/` | the Soofi-S tool-call parser |
| `hermes/`, `opencode/`, `pi/`, `openclaw/` | agent configs; each agent's state and workspace live here too (not versioned) |
| `prometheus/`, `grafana/` | monitoring config and dashboard |
| `gguf/` | GGUF build image and quality script |
| `mlx/` | MLX setup, conversion and quality scripts |
| `scripts/` | start shortcuts for the agents, German corpus builder |
| `usecases/` | the industrial examples |
| `files/` | checkpoints and builds (not versioned), plus the Ollama modelfile |
| `logs/vllm/` | vLLM's log |

Weights are never committed. `docker compose down -v` deletes the Open
WebUI, Prometheus and Grafana volumes (chat history, metrics); Ollama's
models live in `./ollama` and survive it.

## Troubleshooting

- **`The "VLLM_MODEL" variable is not set`** (and the like) — there is no
  `.env`. `cp .env.template .env`.
- **Only one backend at a time.** vLLM, llama.cpp and Ollama each reserve the
  whole GPU. `docker compose down` before switching.
- **vLLM: out of memory at startup** — lower `MAX_MODEL_LEN` (agents need
  ≥ 64000) or `VLLM_GPU_MEMORY_UTILIZATION`; with `VLLM_QUANTIZATION`
  empty the weights need twice the memory. Still too small: take Route B.
- **vLLM: `max_num_seqs (1024) exceeds available Mamba cache blocks`** — the
  card is too small for that many concurrent sequences; keep
  `VLLM_MAX_NUM_SEQS=256` (the template's value) below ~70 GB.
- **`permission denied` writing to `files/` or an agent workspace** — Docker
  created the directory as root because it did not exist at `up`. Remove it
  and `mkdir` it yourself; the `scripts/up_*.sh` shortcuts do that for the
  agents.
- **opencode restarts with `PermissionDenied ... opencode.log`**, or Hermes'
  directory becomes unreadable — the container was started with a plain
  `docker compose up` under the default user id 1000. Set `OPENCODE_UID/GID`
  and `HERMES_UID/GID` in `.env` to `id -u`/`id -g`, or start through
  `scripts/up_opencode.sh` / `scripts/up_agent.sh`.
- **A container does not see a new file in `files/`** — `files/` was
  recreated while the container ran. `docker compose up -d --force-recreate
  <service>`.
- **A config change has no effect** — LiteLLM, Hermes, opencode and OpenClaw
  read their config at startup. `docker compose restart <service>`.
- **Ollama: `realm host "huggingface.co" does not match original host
  "hf.co"`** — an Ollama bug with `HF_TOKEN` set; that is why this repo
  downloads with `hf` and registers the GGUF with `ollama create`.
- **MLX: `ValueError: Invalid type dict received in array initialization`**
  at the first generated token — the checkpoint's `config.json` stores
  `time_step_limit` in a form only transformers decodes. `mlx_convert.sh`
  fixes its own outputs; for any other directory run
  `python3 mlx/sanitize_config_json.py <checkpoint-dir>`.
- **MLX: `No module mlx_lm.models.nemotron_h`** — upgrade mlx-lm
  (`mlx/setup_env.sh` again).

## Status

The serving stack, both quantization pipelines, the agents and the use cases
were tested end to end on a pre-release Soofi-S checkpoint with the identical
architecture, on NVIDIA Blackwell GPUs (Linux, WSL2) and an M-series Mac.
They have **not yet been run against the released `Soofi-S`
download**. One GPU was tested by capping a larger card at 48 GB (FP8) and
80 GB (16 bit), not on cards of that size. [Agents on a Mac](#agents-on-a-mac)
were tested with oMLX on an M-series Mac under Colima. The KV-cache
switches and MLX `QMODE` values other than `affine` are untested. Reports welcome.

---

## Notes for coding agents

You are probably here because a user asked you to quantize, serve or try
Soofi-S. This README is your runbook; the commands above are the supported
paths. (`AGENTS.md` holds the maintainers' notes — useful for *why*
something is the way it is, but do not copy machine-specific values from it.)

**Before running anything, check yourself rather than asking:**

1. **Hardware.** `nvidia-smi` (GPU count and VRAM), or `uname -sm` + memory
   on a Mac, and the free disk for `files/` (FP16 ~60 GB, a GGUF
   build ~90 GB extra, an MLX build ~25 GB extra).
2. **Hugging Face login.** `hf auth whoami`. If the user is not logged in,
   suggest they run `hf auth login` themselves before a download — during
   the beta the model needs an account with access to `Soofi-Project-Beta`;
   a 401 means no login or no access. Never ask for the token in chat.

**When asked to serve the model, ask the user** (propose the default in
brackets, derived from the hardware):

- **Backend**: vLLM (≥ 48 GB VRAM with the default FP8), llama.cpp (smaller GPU), Ollama, or
  oMLX / mlx-lm (Mac)?
- **Variant**: for vLLM `Soofi-S` (the only one); for llama.cpp
  `Q5_K_M` or `Q8_0`; for MLX `6bit-MIX` (or `4bit-MIX` on 32 GB).
- **Extras**: monitoring (Grafana/Prometheus)? An agent — Hermes, opencode,
  Pi, OpenClaw — and if so, which workspace directory may it work in?
- **Context length**: keep 131072, unless memory forces less (agents need
  ≥ 64000).
- **Several GPUs**: use all of them (`VLLM_DP_SIZE` = GPU count)?

**When asked to quantize**: the defaults are 6bit-MIX for MLX and `Q5_K_M`
for GGUF; confirm if the user names something else, and explain the
`Q6_K`/`Q4_K_M` fallback if they ask for those. Offer to run the perplexity
comparison afterwards, and mention it takes a long time.

**When asked to start the use-case demo UI** (`usecases/webui/server.py`):
check which model endpoint is up (`curl localhost:4000/v1/models` for the
Docker stack, otherwise an mlx-lm or oMLX server). If none is, ask whether to
serve the model first (see above) or which endpoint to use, and set
`BASE_URL`/`MODEL` accordingly. Start it in the background and give the user
http://localhost:8765.

**Then:**

- Create `.env` from `.env.template` if missing, and **show the user the
  lines you change** before starting. Set the `*_UID`/`*_GID` entries to
  `id -u`/`id -g`.
- Start with the commands in this README (`docker compose up -d`,
  `scripts/up_agent.sh`, `scripts/up_opencode.sh`, `scripts/pi.sh`), not with
  hand-written `docker run` lines for services that Compose defines.
- Never commit weights or `.env`; downloads go to `files/` (gitignored).
- Verify: wait until `docker compose ps` shows the backend healthy, send one
  request (`curl` as in Route A, or `mlx_lm.generate`), and give the user the
  URLs they now have (Open WebUI, API, Grafana, agent UIs).
- Long steps (downloads, conversion, perplexity sweeps) run for minutes to
  hours: run them in the background and tell the user what is running.

---

## License

Apache License 2.0, see [LICENSE](LICENSE) and [NOTICE](NOTICE).
Copyright 2026 Deutsches Forschungszentrum für Künstliche Intelligenz GmbH
(DFKI). The model weights are not part of this repository and come with
their own license on the Hugging Face Hub.
