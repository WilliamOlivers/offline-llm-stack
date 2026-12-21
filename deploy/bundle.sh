#!/usr/bin/env bash
# Build the USB folder on a connected machine (macOS or Linux, with Docker running).
# Result: dist/offline-llm-usb. Copy it onto a USB disk formatted as exFAT or ext4 (FAT32 cannot hold the model).
#
#   bash deploy/bundle.sh                                      full bundle
#   TARGET_KERNEL=6.8.0-90-generic bash deploy/bundle.sh       also the NVIDIA driver, for that kernel (uname -r on the PC)
#   MOCK=1 bash deploy/bundle.sh                               fake model, no GPU: to test the installation
set -euo pipefail
cd "$(dirname "$0")/.."

# shellcheck source=deploy/versions.env
. deploy/versions.env
MOCK="${MOCK:-0}"
TARGET_KERNEL="${TARGET_KERNEL:-}"
PLATFORM=linux/amd64  # the target PC, whatever this machine is
OUT=dist/offline-llm-usb
CACHE=dist/cache  # keeps the model between builds

sha256() { if command -v sha256sum >/dev/null; then sha256sum "$@"; else shasum -a 256 "$@"; fi; }
die() { echo "ERROR: $*" >&2; exit 1; }

docker info >/dev/null 2>&1 || die "Docker is not running."
VERSION="$(git rev-parse --short=12 HEAD)"
if [ -n "$(git status --porcelain)" ]; then
  VERSION="$VERSION-dirty"
  echo "WARNING: uncommitted changes, this bundle is marked $VERSION."
fi

rm -rf dist/offline-llm-usb
mkdir -p "$OUT/images" "$OUT/models" "$CACHE"

echo "== App image ($PLATFORM)"
APP_IMAGE="offline-llm/app:$VERSION"
python3 scripts/check_whitelist.py
docker build --platform "$PLATFORM" -t "$APP_IMAGE" -f back/Dockerfile .
arch="$(docker image inspect -f '{{.Architecture}}' "$APP_IMAGE")"
[ "$arch" = amd64 ] || die "the app image is $arch, expected amd64."
docker save -o "$OUT/images/app.tar" "$APP_IMAGE"

if [ "$MOCK" = 1 ]; then
  COMPOSE_FILES=compose.yml:compose.mock.yml
  LLM_IMAGE="$APP_IMAGE"
  MODEL_FILE=none
else
  COMPOSE_FILES=compose.yml
  echo "== Model server image"
  LLM_IMAGE="offline-llm/llama:$(echo "$LLAMA_IMAGE" | sed 's/.*sha256://' | cut -c1-12)"
  docker pull --platform "$PLATFORM" "$LLAMA_IMAGE"
  docker tag "$LLAMA_IMAGE" "$LLM_IMAGE"
  docker save -o "$OUT/images/llama.tar" "$LLM_IMAGE"

  echo "== Model $MODEL_FILE"
  if [ ! -f "$CACHE/$MODEL_FILE" ]; then
    # An interrupted download resumes; the final name is only given once the checksum matches.
    curl -fL --retry 5 -C - -o "$CACHE/$MODEL_FILE.part" "$MODEL_URL"
    [ "$(sha256 "$CACHE/$MODEL_FILE.part" | cut -d' ' -f1)" = "$MODEL_SHA256" ] \
      || die "wrong model checksum. Delete $CACHE/$MODEL_FILE.part and run again."
    mv "$CACHE/$MODEL_FILE.part" "$CACHE/$MODEL_FILE"
  fi
  ln "$CACHE/$MODEL_FILE" "$OUT/models/$MODEL_FILE" 2>/dev/null || cp "$CACHE/$MODEL_FILE" "$OUT/models/$MODEL_FILE"

  for suite in $UBUNTU_SUITES; do
    echo "== Host packages for Ubuntu $suite"
    mkdir -p "$OUT/host/$suite"
    docker run --rm -i --platform "$PLATFORM" -v "$PWD/$OUT/host/$suite:/out" \
      -e NVIDIA_DRIVER="$NVIDIA_DRIVER" -e TARGET_KERNEL="$TARGET_KERNEL" \
      -e OWNER="$(id -u):$(id -g)" "ubuntu:$suite" bash -s < deploy/host-packages.sh
  done
  if [ -n "$TARGET_KERNEL" ]; then
    ls "$OUT"/host/*/driver-kernel >/dev/null 2>&1 || die "no NVIDIA $NVIDIA_DRIVER driver package for kernel $TARGET_KERNEL."
  fi
fi

echo "== Scripts and settings"
cp -R deploy/install.sh deploy/verify.sh deploy/load-data.sh deploy/README.md deploy/compose.yml deploy/compose.mock.yml deploy/presets "$OUT/"
cat > "$OUT/bundle.env" <<EOF
COMPOSE_FILE=$COMPOSE_FILES
APP_IMAGE=$APP_IMAGE
LLM_IMAGE=$LLM_IMAGE
MODEL_FILE=$MODEL_FILE
CTX_SIZE=$CTX_SIZE
MOCK=$MOCK
EOF

echo "== Checksums"
export LC_ALL=C
(cd "$OUT" && find . -type f ! -name SHA256SUMS ! -name '.DS_Store' | sort | while IFS= read -r f; do sha256 "$f"; done > SHA256SUMS)

echo
echo "Ready: $OUT ($(du -sh "$OUT" | cut -f1))"
echo "Write this fingerprint down and carry it separately from the USB disk (paper, phone):"
echo
echo "    $(sha256 "$OUT/SHA256SUMS" | cut -d' ' -f1)"
echo
