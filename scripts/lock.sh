#!/bin/sh
# Regenerates all lockfiles using containers only (no local Python/Node toolchain required).
set -eu
for project in backend mcp-server mock-cms; do
  echo "uv lock: $project"
  docker run --rm -v "$PWD/$project:/p" -w /p ghcr.io/astral-sh/uv:0.8-python3.12-bookworm-slim uv lock
done
for project in chat-widget admin-frontend; do
  echo "npm lock: $project"
  docker build -q -f scripts/npm-lock.Dockerfile --output "type=local,dest=$project" "$project" >/dev/null
done
echo "lockfiles updated"
