#!/bin/sh
# Runs vllm/plugins/test_vllm_parser.py in the vLLM image docker/serving.yml serves
# (CPU only, no server). MODEL_DIR: the checkpoint whose tokenizer is used.
set -e
cd "$(dirname "$0")"
MODEL_DIR=${MODEL_DIR:-$PWD/../../files/Soofi-S-FP16}
IMAGE=${IMAGE:-vllm/vllm-openai:v0.26.0}
exec docker run --rm --network none --entrypoint python3 \
  -v "$PWD:/plugins:ro" -v "$MODEL_DIR:/model:ro" \
  "$IMAGE" /plugins/test_vllm_parser.py
