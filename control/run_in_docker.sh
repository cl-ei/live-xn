#!/usr/bin/env bash
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PERSIST_ROOT="${PERSIST_ROOT:-/share/supernas/live-xn}"
DATA_DIR="${DATA_DIR:-$PERSIST_ROOT/control}"
SHARED_DIR="${SHARED_DIR:-$PERSIST_ROOT/shared}"
LIVEKIT_ENV_FILE="$SHARED_DIR/livekit.env"
DOCKER_IMAGE="${DOCKER_IMAGE:-live-xn-control:latest}"
DOCKER_NAME="${DOCKER_NAME:-live-xn-control}"
APP_PORT="${APP_PORT:-18080}"

random_hex() {
    od -An -N "$1" -tx1 /dev/urandom | tr -d ' \n'
}

mkdir -p "$DATA_DIR" "$SHARED_DIR"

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

docker rm -f "$DOCKER_NAME" >/dev/null 2>&1 || true

docker run -d \
    --name "$DOCKER_NAME" \
    --restart=unless-stopped \
    --net host \
    -e "TZ=Asia/Shanghai" \
    -e "APP_PORT=$APP_PORT" \
    -e "DATABASE_PATH=/data/live.db" \
    -e "PUBLIC_BASE_URL=${PUBLIC_BASE_URL:-https://xn.madliar.com:22222}" \
    -e "LIVEKIT_URL=${LIVEKIT_URL:-http://127.0.0.1:7880}" \
    -e "LIVEKIT_PUBLIC_URL=${LIVEKIT_PUBLIC_URL:-wss://xn.madliar.com:22222}" \
    -e "LIVEKIT_API_KEY=$LIVEKIT_API_KEY" \
    -e "LIVEKIT_API_SECRET=$LIVEKIT_API_SECRET" \
    -e "SESSION_SECRET=${SESSION_SECRET:-}" \
    -e "SESSION_HTTPS_ONLY=${SESSION_HTTPS_ONLY:-true}" \
    -e "BROADCAST_TTL_SECONDS=${BROADCAST_TTL_SECONDS:-21600}" \
    -v "$DATA_DIR:/data" \
    "$DOCKER_IMAGE"
