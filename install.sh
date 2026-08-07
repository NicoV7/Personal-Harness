#!/usr/bin/env bash
# BetterAI bootstrap: install the Python CLI with uv, then let
# `betterai install` do the real work (dirs, token, .env, compose,
# adapters, hook scripts). No npx anywhere. Fail loud on anything
# missing - no silent fallbacks (fail-loud-no-retries).
#
# The only required input is the OpenRouter API key. Export it and this
# script runs unattended; everything else defaults:
#     export BETTERAI_OPENROUTER_API_KEY=sk-or-...
#     ./install.sh
# Extra args pass through to `betterai install` (e.g. --openrouter-key,
# --judge-model, --with-memory).
set -euo pipefail

need() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "error: '$1' is required. Install it and re-run." >&2
    exit 1
  }
}

need docker
docker compose version >/dev/null 2>&1 || {
  echo "error: docker compose v2 is required." >&2
  exit 1
}

if ! command -v uv >/dev/null 2>&1; then
  echo "error: 'uv' is required (https://docs.astral.sh/uv/): " >&2
  echo "  curl -LsSf https://astral.sh/uv/install.sh | sh" >&2
  exit 1
fi

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
echo "Installing the betterai CLI from ${REPO_DIR} ..."
uv tool install --force --from "${REPO_DIR}" betterai

echo "Running betterai install (writes ~/.betterai: token, .env, compose, hooks, adapters) ..."
betterai install "$@"

# Build the image locally so `betterai start` uses it without pulling: docker
# compose prefers a present local tag, so a source install needs no registry
# access or `docker login` (essential when the published image is private).
# Opt out with BETTERAI_SKIP_BUILD=1 to pull the published image instead.
if [ "${BETTERAI_SKIP_BUILD:-}" != "1" ]; then
  IMAGE="$(grep -m1 '^BETTERAI_IMAGE=' "$HOME/.betterai/.env" | cut -d= -f2-)"
  echo "Building the container image locally (${IMAGE}) — no registry pull needed ..."
  docker build -t "${IMAGE}" "${REPO_DIR}"
fi

echo "Done. Next: 'betterai start' to bring up the stack, 'betterai index' to ingest the corpus, then 'betterai doctor'."
