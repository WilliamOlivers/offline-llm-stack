#!/usr/bin/env bash
# Build the offline bundle on a connected machine: Python wheels, Docker images, source archive, checksums.
# Result: dist/ (carry it through the airlock, then run scripts/install_offline.sh on the target).
set -euo pipefail
cd "$(dirname "$0")/.."

PYVER="${PYVER:-3.12}"
OUT=dist
rm -rf "$OUT/wheels" "$OUT/images" "$OUT/repo.tar.gz" "$OUT/SHA256SUMS"
mkdir -p "$OUT/wheels" "$OUT/images"

python3 scripts/check_whitelist.py

echo "== Python wheels (target: Python $PYVER, Linux x86_64)"
pip download -r requirements.lock -d "$OUT/wheels" \
  --python-version "$PYVER" --only-binary=:all: \
  --platform manylinux2014_x86_64 --platform manylinux_2_17_x86_64 --platform manylinux_2_28_x86_64 --platform any

echo "== Docker images"
# BUNDLE_PROFILES: which model servers to ship, e.g. "mock,gpu", "mock,ollama" or "mock,gpu,ollama".
export COMPOSE_PROFILES="${BUNDLE_PROFILES:-mock,gpu}"
case ",$COMPOSE_PROFILES," in *,gpu,*) export VLLM_TAG="${VLLM_TAG:?set VLLM_TAG to the validated vLLM version}";; esac
case ",$COMPOSE_PROFILES," in *,ollama,*) export OLLAMA_TAG="${OLLAMA_TAG:?set OLLAMA_TAG to the validated Ollama version}";; esac
docker compose pull --ignore-buildable
docker compose build
docker compose config --images | sort -u | while read -r image; do
  file="$OUT/images/$(echo "$image" | tr '/:' '__').tar"
  echo "saving $image"
  docker save -o "$file" "$image"
done

echo "== Source archive"
if git rev-parse --git-dir >/dev/null 2>&1; then
  git archive --format=tar.gz -o "$OUT/repo.tar.gz" HEAD
else
  tar --exclude=.venv --exclude=dist --exclude=data --exclude=models --exclude=.git -czf "$OUT/repo.tar.gz" .
fi

echo "== Checksums"
(cd "$OUT" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS)
echo "Bundle ready in $OUT/ ($(du -sh "$OUT" | cut -f1)). Also bring model weights separately (./models, or ./models/ollama for Ollama), with their own checksums."
