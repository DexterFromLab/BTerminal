#!/usr/bin/env bash
# Budowanie obrazu sesji agenta (R63 / ZAD-036).
#
#   docker/agent/build.sh                  # bterminal/agent:base
#   docker/agent/build.sh --tools java     # bterminal/agent:java (JDK 21 + Maven)
#   docker/agent/build.sh --tag moj:obraz  # własna nazwa
#   docker/agent/build.sh --claude-version 2.1.263   # inna wersja Claude Code
#
# UID/GID biorą się z użytkownika, który uruchamia skrypt — dom sesji jest
# montowany z hosta, więc prawa muszą się zgadzać.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TOOLS=""
TAG=""
CLAUDE_VERSION=""

while [ $# -gt 0 ]; do
  case "$1" in
    --tools) TOOLS="${2:-}"; shift 2 ;;
    --tag)   TAG="${2:-}";   shift 2 ;;
    --claude-version) CLAUDE_VERSION="${2:-}"; shift 2 ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "nieznany argument: $1" >&2; exit 2 ;;
  esac
done

if [ -z "$TAG" ]; then
  case "$TOOLS" in
    "")   TAG="bterminal/agent:base" ;;
    java) TAG="bterminal/agent:java" ;;
    *)    TAG="bterminal/agent:custom" ;;
  esac
fi

echo "Buduję $TAG (TOOLS='${TOOLS:-brak}', uid=$(id -u), gid=$(id -g))"
docker build \
  ${CLAUDE_VERSION:+--build-arg "CLAUDE_CODE_VERSION=${CLAUDE_VERSION}"} \
  --build-arg "AGENT_UID=$(id -u)" \
  --build-arg "AGENT_GID=$(id -g)" \
  --build-arg "TOOLS=${TOOLS}" \
  -f "$REPO_DIR/docker/agent/Dockerfile" \
  -t "$TAG" \
  "$REPO_DIR"

echo
size_bytes="$(docker image inspect "$TAG" --format '{{.Size}}')"
echo "Gotowe: $TAG, $(( size_bytes / 1048576 )) MiB"
echo "Wpisz $TAG w polu „Obraz” sesji BTerminala."
