#!/bin/bash
# Push helper - NOT tracked by git
# Loads token from .env and pushes current branch

set -euo pipefail

RADAR_DIR="/root/linear-ssm-radar"
ENV_FILE="/root/.openclaw/workspace/.env"

cd "$RADAR_DIR"

# Load PAT
if [ -f "$ENV_FILE" ]; then
    set -a
    source "$ENV_FILE"
    set +a
fi

if [ -z "${RESEARCH_RADAR_GITHUB_TOKEN:-}" ]; then
    echo "ERROR: PAT not found in $ENV_FILE"
    exit 1
fi

# Safety check: no token in data/reports (exclude scripts/ since check logic lives there)
echo "Verifying no token leakage..."
if grep -rq "github_pat" data/ reports/ 2>/dev/null; then
    echo "ERROR: Token found in output files, aborting push"
    exit 1
fi

# Get current branch
BRANCH=$(git rev-parse --abbrev-ref HEAD)

# Push with token embedded in URL (askpass is flaky)
ORIG_URL=$(git remote get-url origin)
TOKEN_URL="https://${RESEARCH_RADAR_GITHUB_TOKEN}@github.com/chasesheep/linear-ssm-radar.git"

git remote set-url origin "$TOKEN_URL"
git push origin "$BRANCH"
git remote set-url origin "$ORIG_URL"

echo "=== Push complete: $BRANCH ==="
