#!/usr/bin/env bash
# Check the running stack: health, GPU use, a real question, network isolation. Exit code 1 if anything fails.
#   sudo bash /opt/offline-llm/verify.sh
set -uo pipefail
cd "$(dirname "$0")" || exit 1
# shellcheck disable=SC1091
. ./.env
failed=0
check() { # check "label" command...
  local label="$1" output
  shift
  if output="$("$@" 2>&1)"; then
    echo "PASS  $label"
  else
    echo "FAIL  $label"
    echo "$output" | tail -3 | sed 's/^/      /'
    failed=1
  fi
}

in_app() { docker compose exec -T app python -c "$1"; }

healthy() { [ "$(docker inspect -f '{{.State.Health.Status}}' "$(docker compose ps -q "$1")")" = healthy ]; }

gpu_used() { # the model's weights must be in GPU memory
  local used need
  used="$(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits | head -1)"
  need=$(( $(stat -c %s "models/$MODEL_FILE") / 1048576 * 9 / 10 ))
  echo "GPU memory used: $used MiB, expected at least $need MiB"
  [ "$used" -ge "$need" ]
}

answers() { # the model must pick the right tool, then write an answer
  in_app '
import json, urllib.request as u
body = json.dumps({"messages": [{"role": "user", "content": "Quel est le statut du moyen A-001 ?"}]}).encode()
r = u.Request("http://127.0.0.1:8080/v1/chat/completions", body, {"Content-Type": "application/json"})
d = json.load(u.urlopen(r, timeout=300))
assert any(s["tool"] == "get_asset_status" for s in d["x_sources"]), d
assert d["choices"][0]["message"]["content"].strip(), d
'
}

local_only() { # every published port is bound to 127.0.0.1
  local ids ips
  ids="$(docker compose ps -q)"
  [ -n "$ids" ] || return 1
  # shellcheck disable=SC2086
  ips="$(docker inspect -f '{{range .NetworkSettings.Ports}}{{range .}}{{println .HostIp}}{{end}}{{end}}' $ids | grep -v '^$' | sort -u)"
  echo "published on: $ips"
  [ "$ips" = 127.0.0.1 ]
}

isolated() { # the configuration is checked too: on an unplugged PC, a failed connection alone proves nothing
  [ "$(docker network inspect -f '{{.Internal}}' offline-llm_internal)" = true ] || return 1
  [ "$(docker network inspect -f '{{index .Options "com.docker.network.bridge.enable_ip_masquerade"}}' offline-llm_local)" = false ] || return 1
  in_app '
import socket
for host in ("1.1.1.1", "8.8.8.8"):
    try:
        socket.create_connection((host, 443), timeout=3)
    except OSError:
        continue
    raise SystemExit("reached " + host)
'
}

check "app is healthy" healthy app
check "model server is healthy" healthy llm
if [ "$MOCK" != 1 ]; then check "model is loaded on the GPU" gpu_used; fi
check "a question gets an answer from the database tools" answers
check "only reachable from this PC" local_only
check "containers cannot reach other networks" isolated

[ "$failed" = 0 ] || echo "See the logs: cd $PWD && sudo docker compose logs --tail 100"
exit "$failed"
