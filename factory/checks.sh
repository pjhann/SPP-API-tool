#!/usr/bin/env bash
# The repo's checks. Exit 0 only when the branch is fit to review.
#
# The gate runs this script from the main checkout with the job's worktree as
# the working directory. Keep it fast, deterministic and non-interactive: no
# watch modes, no prompts, nothing that rewrites files.
#
# INSTALL.md replaces the line below with this project's real commands, e.g.:
#
#   npm ci --prefer-offline
#   npm run lint
#   npm run typecheck
#   npm test -- --run
#   npm run build
set -euo pipefail

# Python deps live in the environment, not the worktree: `pip install -r requirements-dev.txt` once.
# No linter, typechecker or build step in this project; pytest is the check.
if [[ "$(uname -s)" == MINGW* || "$(uname -s)" == MSYS* ]]; then
  # Windows has no 0o600 file modes, so run the tests on Linux in Docker.
  MSYS_NO_PATHCONV=1 docker run --rm -v "$(pwd -W):/app" -w /app python:3.12-slim \
    sh -c "pip install -q -r requirements-dev.txt && python -m pytest -q -p no:cacheprovider"
  exit
fi
python3 -m pytest -q
