#!/usr/bin/env bash
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PERSIST_ROOT="${PERSIST_ROOT:-/share/supernas/live-xn}"
MEDIA_DATA_DIR="${MEDIA_DATA_DIR:-$PERSIST_ROOT/media}"
SHARED_DIR="${SHARED_DIR:-$PERSIST_ROOT/shared}"
LIVEKIT_ENV_FILE="$SHARED_DIR/livekit.env"
DOCKER_IMAGE="${DOCKER_IMAGE:-live-xn-media:latest}"
DOCKER_NAME="${DOCKER_NAME:-live-xn-media}"

random_hex() {
    od -An -N "$1" -tx1 /dev/urandom | tr -d ' \n'
}

mkdir -p "$MEDIA_DATA_DIR" "$SHARED_DIR"

# LiveKit 密钥自动生成并持久化，media 和 control 共用同一份
if [ -f "$LIVEKIT_ENV_FILE" ]; then
    set -a
    . "$LIVEKIT_ENV_FILE"
    set +a
else
    LIVEKIT_API_KEY="${LIVEKIT_API_KEY:-livexn$(random_hex 4)}"
    LIVEKIT_API_SECRET="${LIVEKIT_API_SECRET:-$(random_hex 32)}"
    umask 077
    {
        printf 'LIVEKIT_API_KEY=%s\n' "$LIVEKIT_API_KEY"
        printf 'LIVEKIT_API_SECRET=%s\n' "$LIVEKIT_API_SECRET"
    } > "$LIVEKIT_ENV_FILE"
    chmod 600 "$LIVEKIT_ENV_FILE"
fi
: "${LIVEKIT_API_KEY:?LIVEKIT_API_KEY missing in $LIVEKIT_ENV_FILE}"
: "${LIVEKIT_API_SECRET:?LIVEKIT_API_SECRET missing in $LIVEKIT_ENV_FILE}"

RUNTIME_CONFIG="$MEDIA_DATA_DIR/livekit.yaml"

python3 - "$SCRIPT_DIR/livekit.yaml.template" "$RUNTIME_CONFIG" "$LIVEKIT_API_KEY" "$LIVEKIT_API_SECRET" <<'PY'
import pathlib
import sys

template = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
config = template.replace("__API_KEY__", sys.argv[3]).replace("__API_SECRET__", sys.argv[4])
pathlib.Path(sys.argv[2]).write_text(config, encoding="utf-8")
PY
chmod 600 "$RUNTIME_CONFIG"

docker rm -f "$DOCKER_NAME" >/dev/null 2>&1 || true

docker run -d \
    --name "$DOCKER_NAME" \
    --restart=unless-stopped \
    --net host \
    -v "$RUNTIME_CONFIG:/etc/livekit.yaml:ro" \
    "$DOCKER_IMAGE" \
    --config /etc/livekit.yaml
