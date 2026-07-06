#!/bin/bash
# Research Radar - Daily Auto-Run
# Runs at 08:00 CST, pushes to kimi-inbox/YYYY-MM-DD

set -euo pipefail

RADAR_DIR="/root/linear-ssm-radar"
ENV_FILE="/root/linear-ssm-radar/.env"
LOG_FILE="/tmp/radar-$(date +%Y%m%d).log"

exec >> "$LOG_FILE" 2>&1

echo "=== Radar Auto-Run: $(date '+%Y-%m-%d %H:%M:%S') ==="

# Load PAT from .env (safer: source the file instead of xargs)
if [ -f "$ENV_FILE" ]; then
    set -a
    source "$ENV_FILE"
    set +a
fi

if [ -z "${RESEARCH_RADAR_GITHUB_TOKEN:-}" ]; then
    echo "ERROR: PAT not found in $ENV_FILE"
    exit 1
fi

cd "$RADAR_DIR"

# Pull latest main to avoid conflicts
git fetch origin main 2>/dev/null || true
git checkout main 2>/dev/null || git checkout -b main
git reset --hard origin/main 2>/dev/null || true

# Run scan
TODAY=$(date +%Y-%m-%d)
BRANCH="kimi-inbox/$TODAY"
echo "Running scan for $TODAY..."

if git show-ref --verify --quiet "refs/heads/$BRANCH"; then
    # Branch exists locally (e.g., re-run): checkout and reset to branch HEAD
    git checkout "$BRANCH"
    git reset --hard "origin/$BRANCH" 2>/dev/null || true
else
    # Fresh run from main
    git checkout main 2>/dev/null || git checkout -b main
    git reset --hard origin/main 2>/dev/null || true
fi

python3 scripts/daily_scan.py

# Safety check: no token in outputs (only check data/ and reports/)
echo "Verifying no token leakage..."
if [ -n "${RESEARCH_RADAR_GITHUB_TOKEN:-}" ]; then
    # Write token to temp file to avoid exposing it in command line (ps could see it)
    echo "$RESEARCH_RADAR_GITHUB_TOKEN" > /tmp/.token_check
    if grep -rqF -f /tmp/.token_check data/ reports/ 2>/dev/null; then
        echo "ERROR: Token found in output files, aborting push"
        rm -f /tmp/.token_check
        exit 1
    fi
    rm -f /tmp/.token_check
fi

# Commit and push to inbox branch
git checkout -b "$BRANCH" 2>/dev/null || git checkout "$BRANCH"

git add -A
git diff --cached --quiet && { echo "No changes to push"; exit 0; }

git commit -m "[radar] $TODAY daily scan (auto)"

# Push with token via askpass
cat > /tmp/radar_askpass.sh << EOF
#!/bin/bash
echo "$RESEARCH_RADAR_GITHUB_TOKEN"
EOF
chmod 700 /tmp/radar_askpass.sh

GIT_ASKPASS=/tmp/radar_askpass.sh git push origin "$BRANCH"

echo "=== Push complete: $BRANCH ==="
rm -f /tmp/radar_askpass.sh
