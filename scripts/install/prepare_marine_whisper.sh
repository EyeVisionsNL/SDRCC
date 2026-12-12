#!/usr/bin/env bash
# Optional experimental speech recognition. Run as the SDRCC service user.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
RUNTIME="$ROOT/data/traffic_voice/whisper"
MODEL="$RUNTIME/ggml-small-q5_1.bin"
SRC="$RUNTIME/src"
CLI="$SRC/build/bin/whisper-cli"
GPU_CLI="$SRC/build-vulkan/bin/whisper-cli"
SHA=4979e04f5dcaccb36057e059bbaed8a2f5288315
MODEL_SHA=6fe57ddcfdd1c6b07cdcc73aaf620810ce5fc771

if [[ "$EUID" == 0 ]]; then
    echo "Run without sudo, as the SDRCC service user." >&2
    exit 1
fi
if [[ "${1:-}" == --disable ]]; then
    rm -f "$RUNTIME/enabled"
    echo "Marine speech recognition disabled (any current inference may finish)."
    exit 0
fi
PREPARE_ONLY=0
case "${1:-}" in
    --prepare-only) PREPARE_ONLY=1 ;;
    "") ;;
    *) echo "Usage: bash $0 [--disable|--prepare-only]" >&2; exit 2 ;;
esac
for cmd in git cmake c++ curl sha1sum nice; do
    command -v "$cmd" >/dev/null || {
        echo "Missing $cmd. Install: sudo apt install git cmake build-essential curl" >&2
        exit 1
    }
done
mkdir -p "$RUNTIME"
if [[ ! -d "$SRC/.git" ]]; then
    git clone --depth 1 --branch v1.8.2 https://github.com/ggml-org/whisper.cpp.git "$SRC"
fi
[[ "$(git -C "$SRC" rev-parse HEAD)" == "$SHA" ]] || {
    echo "Unexpected Whisper source revision. Refusing to build." >&2
    exit 1
}
if [[ ! -x "$CLI" ]]; then
    cmake -S "$SRC" -B "$SRC/build" -DCMAKE_BUILD_TYPE=Release -DWHISPER_BUILD_TESTS=OFF -DGGML_NATIVE=ON
    nice -n 10 cmake --build "$SRC/build" --config Release --target whisper-cli -j2
fi
if ! printf '%s  %s\n' "$MODEL_SHA" "$MODEL" | sha1sum -c --status; then
    curl -fL --retry 3 -o "$MODEL.part" https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small-q5_1.bin
    printf '%s  %s\n' "$MODEL_SHA" "$MODEL.part" | sha1sum -c
    mv "$MODEL.part" "$MODEL"
fi
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
nice -n 10 "$CLI" -m "$MODEL" -f "$SRC/samples/jfk.wav" -t 2 -l en -ng -nt -otxt -of "$TMP/test"
[[ -s "$TMP/test.txt" ]] || { echo "Whisper smoke test returned no text." >&2; exit 1; }
echo "Whisper smoke test:"
cat "$TMP/test.txt"
# Optional hardware probe; never fail the CPU installation because of Vulkan.
gpu_access=0
for node in /dev/dri/renderD*; do
    if [[ -c "$node" && -r "$node" && -w "$node" ]]; then gpu_access=1; break; fi
done
if ((gpu_access)); then
    echo "Testing optional Vulkan GPU support..."
    touch "$RUNTIME/vulkan-unavailable"
    if { [[ -x "$GPU_CLI" ]] || {
        command -v glslc >/dev/null &&
        cmake -S "$SRC" -B "$SRC/build-vulkan" -DCMAKE_BUILD_TYPE=Release -DWHISPER_BUILD_TESTS=OFF -DGGML_VULKAN=ON &&
        nice -n 15 cmake --build "$SRC/build-vulkan" --config Release --target whisper-cli -j2
    }; } &&
       timeout 180 nice -n 10 "$GPU_CLI" -m "$MODEL" -f "$SRC/samples/jfk.wav" -t 2 -l en -nt -otxt -of "$TMP/gpu" >"$TMP/gpu.log" 2>&1 &&
       grep -Eq 'using Vulkan[0-9]+ backend' "$TMP/gpu.log" &&
       [[ -s "$TMP/gpu.txt" ]]; then
        rm -f "$RUNTIME/vulkan-unavailable"
        echo "Vulkan GPU smoke test passed."
    else
        echo "WARNING: Vulkan GPU test failed; CPU engine remains available."
        [[ ! -f "$TMP/gpu.log" ]] || tail -n 12 "$TMP/gpu.log"
    fi
else
    echo "No accessible hardware render device; using CPU."
fi
if ((PREPARE_ONLY)); then
    echo "Marine speech engine prepared; existing enable setting unchanged."
else
    touch "$RUNTIME/enabled"
    echo "Marine speech recognition enabled. New completed Marine recordings will be transcribed automatically."
fi
