#!/usr/bin/env bash
# Install from the offline bundle on the target machine (no internet). Run from the repository root,
# with the bundle in ./dist (images, wheels, SHA256SUMS).
set -euo pipefail
cd "$(dirname "$0")/.."

[ -f .env ] || { echo "Create .env from .env.example first (pin image versions, set passwords)."; exit 1; }

echo "== Verifying checksums"
(cd dist && sha256sum -c SHA256SUMS --quiet)

echo "== Loading Docker images"
for image in dist/images/*.tar; do
  docker load -i "$image"
done

echo "== Building the back-end image from local wheels"
export OFFLINE=1
docker compose build back

echo "== Starting"
docker compose up -d
docker compose ps
echo "Next: load data (make load-docker), then check 'docker compose exec back python -c \"import urllib.request as u; u.urlopen(\\\"http://example.com\\\", timeout=3)\"' FAILS (no outbound access)."
