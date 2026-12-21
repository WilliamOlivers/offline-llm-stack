#!/usr/bin/env bash
# Load real data from a folder holding assets.csv, incidents.csv and fmea.xlsx. The dataset's rows are replaced.
#   sudo bash /opt/offline-llm/load-data.sh /path/to/folder ["Dataset name"]
set -euo pipefail
[ $# -ge 1 ] || { echo "Usage: sudo bash load-data.sh FOLDER [\"Dataset name\"]" >&2; exit 1; }
folder="$(cd "$1" && pwd)"
name="${2:-Données initiales}"
for f in assets.csv incidents.csv fmea.xlsx; do
  [ -f "$folder/$f" ] || { echo "ERROR: $folder/$f is missing." >&2; exit 1; }
done
cd "$(dirname "$0")"
# Sent through a pipe, into memory: the container never sees the folder itself.
tar -C "$folder" -cf - assets.csv incidents.csv fmea.xlsx | docker compose exec -T app sh -c '
  set -e
  trap "rm -rf /tmp/load-data" EXIT
  mkdir /tmp/load-data
  tar -C /tmp/load-data --no-same-owner -xf -
  python -m ingestion.load --data /tmp/load-data --db "$DATABASE_URL" --dataset "$1"' sh "$name"
