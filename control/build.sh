#!/usr/bin/env bash
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
DOCKER_IMAGE="${DOCKER_IMAGE:-live-xn-control:latest}"

cd "$SCRIPT_DIR"
docker build -t "$DOCKER_IMAGE" .
