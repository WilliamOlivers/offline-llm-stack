#!/usr/bin/env bash
# Install or update the stack on the offline PC (Ubuntu LTS, x86_64). No internet needed. Safe to run again.
#   sudo bash install.sh [--demo]      --demo also loads synthetic data
# Check the fingerprint first: see README.md.
set -euo pipefail
cd "$(dirname "$0")"
SRC="$PWD"
DEST=/opt/offline-llm
DEMO=0

die() { echo "ERROR: $*" >&2; exit 1; }
step() { echo; echo "== $*"; }

for arg in "$@"; do
  case "$arg" in
    --demo) DEMO=1 ;;
    *) die "unknown option: $arg" ;;
  esac
done

[ "$(id -u)" = 0 ] || die "run with sudo: sudo bash install.sh"
[ "$(uname -m)" = x86_64 ] || die "this bundle is for x86_64 PCs."
[ -f SHA256SUMS ] || die "SHA256SUMS is missing: incomplete copy."

step "Checking every file (a few minutes for the model)"
sha256sum --check --quiet --strict SHA256SUMS || die "a file is damaged or was changed. Copy the bundle again."
echo "All files match."

# shellcheck disable=SC1091
. ./bundle.env

# Install packages from the bundle only: the PC's own apt sources are ignored.
apt_offline() {
  local repo="$SRC/host/$SUITE" tmp
  [ -f "$repo/Packages" ] || die "no packages for Ubuntu $SUITE in this bundle (UBUNTU_SUITES in deploy/versions.env)."
  tmp="$(mktemp -d)"
  ln -s "$repo" "$tmp/repo"  # avoids spaces in the USB path
  mkdir -p "$tmp/lists/partial"
  # Trusted because the checksums above cover this folder.
  echo "deb [trusted=yes] file:$tmp/repo ./" > "$tmp/offline.list"
  local opts=(-o "Dir::Etc::sourcelist=$tmp/offline.list" -o Dir::Etc::sourceparts=/dev/null -o "Dir::State::lists=$tmp/lists" -o APT::Sandbox::User=root)
  apt-get "${opts[@]}" update -qq
  DEBIAN_FRONTEND=noninteractive apt-get "${opts[@]}" install -y --no-install-recommends "$@"
  rm -rf "${tmp:?}"
}

# shellcheck disable=SC1091
SUITE="$(. /etc/os-release; echo "${VERSION_CODENAME:-unknown}")"

if [ "$MOCK" != 1 ]; then
  step "NVIDIA driver"
  if ! nvidia-smi >/dev/null 2>&1; then
    if [ -f "host/$SUITE/driver-kernel" ]; then
      read -r kernel modules driver < "host/$SUITE/driver-kernel"
      [ "$kernel" = "$(uname -r)" ] || die "the bundled driver is for kernel $kernel, this PC runs $(uname -r). Rebuild the bundle with TARGET_KERNEL=$(uname -r)."
      if dpkg -s "$modules" >/dev/null 2>&1; then
        die "the driver is installed but nvidia-smi fails. Restart the PC; if it still fails, see: sudo dmesg | grep -i nvidia"
      fi
      apt_offline "$modules" "$driver"
      echo
      echo "Driver installed. Restart the PC, then run this script again."
      exit 0
    fi
    die "no working NVIDIA driver. Rebuild the bundle with TARGET_KERNEL=$(uname -r) (see README.md)."
  fi
  nvidia-smi --query-gpu=name,driver_version,memory.total --format=csv,noheader
  vram="$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits | head -1)"
  need=$(( $(stat -c %s "models/$MODEL_FILE") / 1048576 + 4096 ))
  [ "$vram" -ge "$need" ] || die "the model needs about $need MiB of GPU memory, this card has $vram MiB."
fi

step "Docker"
missing=()
command -v docker >/dev/null || missing+=(docker.io)
docker compose version >/dev/null 2>&1 || missing+=(docker-compose-v2)
if [ "$MOCK" != 1 ]; then command -v nvidia-ctk >/dev/null || missing+=(nvidia-container-toolkit); fi
if [ "${#missing[@]}" -gt 0 ]; then
  echo "Installing: ${missing[*]}"
  apt_offline "${missing[@]}"
fi
if command -v systemctl >/dev/null && [ -d /run/systemd/system ]; then systemctl enable --now docker; fi
runtimes="$(docker info --format '{{json .Runtimes}}' 2>/dev/null || true)"
if [ "$MOCK" != 1 ] && [[ "$runtimes" != *nvidia* ]]; then
  nvidia-ctk runtime configure --runtime=docker
  systemctl restart docker
fi
docker info >/dev/null 2>&1 || die "Docker does not start. See: journalctl -u docker"
docker compose version

step "Copying to $DEST"
mkdir -p "$DEST/models" "$DEST/presets"
if [ "$MOCK" != 1 ] && ! cmp -s "models/$MODEL_FILE" "$DEST/models/$MODEL_FILE"; then
  size="$(stat -c %s "models/$MODEL_FILE")"
  free="$(df -B1 --output=avail "$DEST" | tail -1)"
  [ "$free" -gt $((size + 10737418240)) ] || die "not enough disk space on $DEST: $((size / 1073741824 + 10)) GB needed."
  cp "models/$MODEL_FILE" "$DEST/models/$MODEL_FILE.part"
  mv "$DEST/models/$MODEL_FILE.part" "$DEST/models/$MODEL_FILE"
fi
cp compose.yml compose.mock.yml verify.sh load-data.sh README.md "$DEST/"
cp presets/*.env "$DEST/presets/"
cp bundle.env "$DEST/.env"
chown -R root:root "$DEST"
chmod -R u=rwX,go=rX "$DEST"  # the containers run as unprivileged users and must read the model and presets

step "Loading the images"
for image in images/*.tar; do docker load -i "$image"; done

step "Starting (loading the model can take a few minutes)"
cd "$DEST"
if ! docker compose up -d --wait --wait-timeout 900 --remove-orphans; then
  docker compose ps -a
  docker compose logs --tail 40
  die "the stack did not start. The messages above say why."
fi

if [ "$DEMO" = 1 ]; then
  step "Loading synthetic data"
  docker compose exec -T app sh -c 'python -m synth.generate --out /tmp/synth && python -m ingestion.load --data /tmp/synth --db "$DATABASE_URL"'
fi

step "Verifying"
bash verify.sh

echo
echo "Done. Open http://127.0.0.1:8080 on this PC. The USB disk can be removed."
