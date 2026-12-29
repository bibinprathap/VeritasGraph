#!/bin/bash
set -euo pipefail
port=${1:-8200}
[[ "$port" =~ ^[0-9]+$ ]]
dir=$(mktemp -d "${XDG_RUNTIME_DIR:?}/vg-demo.XXXXXXXX")
name="vg-demo-$port"
here=$(cd "$(dirname "$0")" && pwd)
cleanup() {
    if [[ -n "${gateway:-}" ]]; then kill "$gateway" 2>/dev/null || true; fi
    if [[ -n "${proxy:-}" ]]; then kill "$proxy" 2>/dev/null || true; fi
    unlink "$dir/models.sock" 2>/dev/null || true
    if [[ -n "${container:-}" ]]; then docker stop -t 4 "$container" >/dev/null || true; fi
    unlink "$dir/studio.sock" 2>/dev/null || true
    rmdir "$dir" || true
}
trap cleanup EXIT
trap 'exit 0' TERM INT
"$here/../../.venv/bin/python" -I "$here/inference.py" "$dir/models.sock" &
gateway=$!
for i in {1..50}; do
    [[ -S "$dir/models.sock" ]] && break
    sleep .1
done
[[ -S "$dir/models.sock" ]]
container=$(docker run -d --rm --name "$name" --network none --read-only \
    --user "$(id -u):$(id -g)" --cap-drop ALL --security-opt no-new-privileges \
    --memory 768m --memory-swap 768m --cpus 1 --pids-limit 96 \
    --log-opt max-size=2m --log-opt max-file=2 \
    --tmpfs /data:rw,noexec,nosuid,nodev,size=192m,mode=0700,uid="$(id -u)" \
    --tmpfs /tmp:rw,noexec,nosuid,nodev,size=96m,mode=1777 \
    --mount "type=bind,source=$dir,target=/socket" veritasgraph-public:local)
for i in {1..30}; do
    if curl -fsS --unix-socket "$dir/studio.sock" http://localhost/ready 2>/dev/null; then
        socat "TCP4-LISTEN:$port,bind=127.0.0.1,reuseaddr,fork,max-children=96" "UNIX-CONNECT:$dir/studio.sock" &
        proxy=$!
        docker wait "$container" >/dev/null &
        wait -n
        exit 1
    fi
    sleep 1
done
exit 1
