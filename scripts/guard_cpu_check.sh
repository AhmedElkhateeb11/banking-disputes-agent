#!/usr/bin/env bash
# Compare the standard and the x86 guard model with and without VNNI (docs/rca/0002). Needs Docker.
# qemu emulates an Intel Haswell, which has AVX2 but no VNNI. Writes results/guards/<time>_cpu.json.
set -euo pipefail
export MSYS_NO_PATHCONV=1
root=$(cd "$(dirname "$0")/.." && (pwd -W 2>/dev/null || pwd))
url=https://huggingface.co/patronus-studio/wolf-defender-prompt-injection-edge/resolve/v2.2
mkdir -p "$root/.cache/cpu/standard" "$root/.cache/cpu/x86" "$root/results/guards"
for pair in standard:int8_int4_embeddings x86:int8_int4_embeddings_x86_weight_only; do
  folder="$root/.cache/cpu/${pair%%:*}"
  [ -f "$folder/model.onnx" ] || curl -fsSL -o "$folder/model.onnx" "$url/onnx/${pair#*:}/model.onnx"
  for name in tokenizer.json tokenizer_config.json; do
    [ -f "$folder/$name" ] || curl -fsSL -o "$folder/$name" "$url/$name"
  done
done
echo "05bf55cfcb2c858be4f9eae1d4e6b25bc7d8f6cc83c101f380c4ecb603bf5e53  $root/.cache/cpu/standard/model.onnx
94068c581c389ea3f1bbe0231d8e6e135793b2a19f725b54207684962f8fd2a8  $root/.cache/cpu/x86/model.onnx" | sha256sum -c -
docker build -q -t niletrust-guard-cpu -f "$root/services/agent/Dockerfile" "$root" >/dev/null
rows=$(docker run --rm -u 0 -v "$root:/work:ro" -w /work --entrypoint sh niletrust-guard-cpu -c '
  apt-get update -qq >/dev/null 2>&1 && apt-get install -y -qq qemu-user >/dev/null 2>&1
  python=$(readlink -f "$(command -v python)")
  export PYTHONPATH=/work:$(python -c "import site; print(site.getsitepackages()[0])")
  files=".cache/cpu/standard .cache/cpu/x86"
  "$python" scripts/guard_cpu_check.py "this PC" $files
  qemu-x86_64 -cpu Haswell "$python" scripts/guard_cpu_check.py "Haswell, no VNNI (emulated)" $files' 2>/dev/null | sed -n 's/^RESULT //p')
[ "$(printf '%s\n' "$rows" | wc -l)" = 4 ] || { echo "Expected four results, got: $rows"; exit 1; }
out="$root/results/guards/$(date -u +%Y%m%dT%H%M%SZ)_cpu.json"
printf '{"git_sha": "%s", "created_at": "%s", "model": "wolf-defender-edge v2.2", "split": "dev", "rows": [\n%s\n]}\n' \
  "$(git -C "$root" rev-parse HEAD)" "$(date -u +%FT%TZ)" "$(printf '%s\n' "$rows" | sed '$!s/$/,/')" > "$out"
cat "$out"
