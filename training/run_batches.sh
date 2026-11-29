#!/bin/sh
# Run on a dedicated trainer with the project Compose stack and mounted HF weights.
set -eu
umask 077
cd "$(dirname "$0")/.."
: "${TRAIN_SITE:?请设置 TRAIN_SITE}"
: "${TRAIN_BASE:?请设置本地 Qwen2.5-VL 权重目录 TRAIN_BASE}"
python=${TRAIN_PYTHON:-python3}
root=${TRAIN_STATE:-runtime/model-iterations}
mkdir -p "$root"
temp=$(mktemp -d "$root/check.XXXXXX")
trap 'rm -rf "$temp"' EXIT
trap 'exit 1' HUP INT TERM
case "${1:-}" in ''|--watch) ;; *) exit 2 ;; esac
while :; do
    docker compose exec -T worker python -m app.feedback --site "$TRAIN_SITE" --manifest-only > "$temp/index.zip"
    code=0
    "$python" training/batches.py --dataset "$temp/index.zip" --state-dir "$root" --check || code=$?
    case "$code" in
        0) docker compose exec -T worker python -m app.feedback --site "$TRAIN_SITE" > "$temp/data.zip"
           "$python" training/iterate.py train --dataset "$temp/data.zip" --base "$TRAIN_BASE" --state-dir "$root"
           rm -f "$temp/data.zip" ;;
        3) ;;
        *) exit "$code" ;;
    esac
    [ "${1:-}" = "--watch" ] || break
    sleep 86400
done
