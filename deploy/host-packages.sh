#!/usr/bin/env bash
# Runs inside an ubuntu:<suite> container, started by bundle.sh. Fills /out with a small apt repository:
# Docker, Compose, the NVIDIA Container Toolkit, and the NVIDIA driver when TARGET_KERNEL is set.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
# Dependencies are resolved against the bare image: tools installed below must not hide packages the PC lacks.
cp /var/lib/dpkg/status /tmp/bare-status
apt-get update -qq
apt-get install -y -qq --no-install-recommends ca-certificates curl gnupg dpkg-dev >/dev/null

curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | gpg --dearmor -o /usr/share/keyrings/nvidia-toolkit.gpg
echo "deb [signed-by=/usr/share/keyrings/nvidia-toolkit.gpg] https://nvidia.github.io/libnvidia-container/stable/deb/amd64 /" \
  > /etc/apt/sources.list.d/nvidia-toolkit.list
apt-get update -qq

packages=(docker.io docker-compose-v2 nvidia-container-toolkit)
if [ -n "${TARGET_KERNEL:-}" ]; then
  modules="linux-modules-nvidia-${NVIDIA_DRIVER}-open-${TARGET_KERNEL}"
  # These modules are signed by Canonical: they load with Secure Boot on, and need no compiler.
  if apt-cache show "$modules" >/dev/null 2>&1; then
    packages+=("$modules" "nvidia-driver-${NVIDIA_DRIVER}-open")
    echo "$TARGET_KERNEL $modules nvidia-driver-${NVIDIA_DRIVER}-open" > /out/driver-kernel
  else
    echo "No $modules in this Ubuntu release: driver not included here."
  fi
fi

apt-get clean
apt-get -o Dir::State::status=/tmp/bare-status install -y -qq --no-install-recommends --download-only "${packages[@]}" >/dev/null
for deb in /var/cache/apt/archives/*.deb; do
  name="$(basename "$deb")"
  cp "$deb" "/out/${name//%3a/_}"  # apt would decode "%3a" and not find the file
done
cd /out
dpkg-scanpackages --multiversion . /dev/null 2>/dev/null > Packages
echo "$(find . -name '*.deb' | wc -l) packages, $(du -sh . | cut -f1)"
chown -R "$OWNER" /out
