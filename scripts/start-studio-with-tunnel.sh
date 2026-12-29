#!/bin/bash
# VeritasGraph Studio - Auto-publish a Cloudflare Tunnel demo link
# -----------------------------------------------------------------
# Starts the studio_api FastAPI server, opens a Cloudflare quick tunnel,
# then rewrites docs/studio/index.html with the new public URL and pushes
# it to GitHub. The stable demo link stays the same:
#   https://bibinprathap.github.io/VeritasGraph/studio/
# Only docs/studio/index.html changes each run (the README is untouched).
#
# Designed to be launched on boot via the systemd unit in this folder.

set -euo pipefail

# =============================================================================
# CONFIGURATION
# =============================================================================
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

# Load GITHUB_TOKEN / STUDIO_API_TOKENS from .env if not already in the environment
ENV_FILE="$REPO_DIR/.env"
if [ -f "$ENV_FILE" ]; then
    # shellcheck disable=SC2046
    export $(grep -E '^(GITHUB_TOKEN|STUDIO_API_TOKENS)=' "$ENV_FILE" | xargs) || true
fi

GITHUB_REPO="bibinprathap/VeritasGraph"
REDIRECT_FILE_PATH="docs/studio/index.html"

STUDIO_HOST="127.0.0.1"
STUDIO_PORT="8200"
PYTHON_BIN="$REPO_DIR/.venv/bin/python"
UVICORN_BIN="$REPO_DIR/.venv/bin/uvicorn"
LOG_FILE="$REPO_DIR/studio-tunnel.log"

# Studio runtime knobs (kept in sync with studio_api/README.md)
export STUDIO_DATA_DIR="${STUDIO_DATA_DIR:-$REPO_DIR/studio_api/data}"
export STUDIO_EVAL_STEP_SECONDS="${STUDIO_EVAL_STEP_SECONDS:-2}"
export STUDIO_FT_STEP_SECONDS="${STUDIO_FT_STEP_SECONDS:-3}"

# The tunnel makes Studio reachable from the public internet, so it must never
# run without authentication. Use STUDIO_API_TOKENS when provided; otherwise
# generate an admin token once and keep it in a 0600 file (never in the log).
TOKEN_FILE="$REPO_DIR/.studio-api-token"
if [ "${STUDIO_AUTH:-}" = "off" ]; then
    echo "Refusing to expose Studio through a public tunnel with STUDIO_AUTH=off." >&2
    exit 1
fi
if [ -z "${STUDIO_API_TOKENS:-}" ]; then
    if [ ! -s "$TOKEN_FILE" ]; then
        (umask 077 && "$REPO_DIR/.venv/bin/python" -c 'import secrets; print(secrets.token_urlsafe(32))' > "$TOKEN_FILE")
    fi
    chmod 600 "$TOKEN_FILE"
    STUDIO_API_TOKENS="$(tr -d '[:space:]' < "$TOKEN_FILE"):admin"
    export STUDIO_API_TOKENS
fi

# Keep only one instance active (common on reboot + manual start overlap).
LOCK_FILE="/tmp/veritasgraph-studio-tunnel.lock"
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
    echo "Another start-studio-with-tunnel instance is already running. Exiting."
    exit 0
fi

# =============================================================================
# DO NOT EDIT BELOW THIS LINE
# =============================================================================
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; CYAN='\033[0;36m'; NC='\033[0m'

log()   { echo -e "${GREEN}[$(date '+%Y-%m-%d %H:%M:%S')]${NC} $1"        | tee -a "$LOG_FILE"; }
warn()  { echo -e "${YELLOW}[$(date '+%Y-%m-%d %H:%M:%S')] WARN:${NC} $1" | tee -a "$LOG_FILE"; }
error() { echo -e "${RED}[$(date '+%Y-%m-%d %H:%M:%S')] ERROR:${NC} $1"   | tee -a "$LOG_FILE"; }

require_cmd() {
    local cmd="$1"
    if ! command -v "$cmd" >/dev/null 2>&1; then
        error "Missing required command: $cmd"
        exit 1
    fi
}

require_cmd git
require_cmd curl
require_cmd cloudflared
require_cmd flock

# If no explicit token is provided, try using the stored GitHub CLI token for
# the repository owner account. This keeps restart-time pushes non-interactive.
if [ -z "${GITHUB_TOKEN:-}" ] && command -v gh >/dev/null 2>&1; then
    GH_TOKEN_ACCOUNT="${GITHUB_TOKEN_ACCOUNT:-bibinprathap}"
    GH_TOKEN_FALLBACK="$(gh auth token -u "$GH_TOKEN_ACCOUNT" 2>/dev/null || true)"
    if [ -n "$GH_TOKEN_FALLBACK" ]; then
        export GITHUB_TOKEN="$GH_TOKEN_FALLBACK"
    fi
fi

if [ ! -x "$UVICORN_BIN" ]; then
    error "uvicorn not found or not executable: $UVICORN_BIN"
    exit 1
fi

# Prefer explicit override, then origin default branch, then restored-main.
resolve_publish_branch() {
    if [ -n "${STUDIO_PUBLISH_BRANCH:-}" ]; then
        echo "$STUDIO_PUBLISH_BRANCH"
        return 0
    fi

    local origin_head
    origin_head=$(git -C "$REPO_DIR" symbolic-ref --quiet --short refs/remotes/origin/HEAD 2>/dev/null || true)
    if [ -n "$origin_head" ]; then
        echo "${origin_head#origin/}"
        return 0
    fi

    if git -C "$REPO_DIR" show-ref --verify --quiet refs/heads/restored-main || git -C "$REPO_DIR" show-ref --verify --quiet refs/remotes/origin/restored-main; then
        echo "restored-main"
    else
        echo "master"
    fi
}

GITHUB_BRANCH="$(resolve_publish_branch)"

resolve_push_remote() {
    if [ -n "${GITHUB_TOKEN:-}" ]; then
        echo "https://${GITHUB_TOKEN}@github.com/${GITHUB_REPO}.git"
        return 0
    fi

    local origin_push
    origin_push=$(git -C "$REPO_DIR" remote get-url --push origin 2>/dev/null || true)
    if [ -n "$origin_push" ]; then
        echo "[$(date '+%Y-%m-%d %H:%M:%S')] WARN: GITHUB_TOKEN is not set; using existing origin push credentials." | tee -a "$LOG_FILE" >&2
        echo "$origin_push"
        return 0
    fi

    echo "[$(date '+%Y-%m-%d %H:%M:%S')] WARN: GITHUB_TOKEN is not set and origin push URL is unavailable; redirect updates will be local only." | tee -a "$LOG_FILE" >&2
    echo ""
}

can_push_remote() {
    local remote_url="$1"
    [ -n "$remote_url" ] || return 1

    # Avoid hanging for credentials when running under systemd.
    if GIT_TERMINAL_PROMPT=0 git ls-remote "$remote_url" -h "refs/heads/${GITHUB_BRANCH}" >/dev/null 2>&1; then
        return 0
    fi
    return 1
}

PUSH_REMOTE="$(resolve_push_remote)"
if [ -n "$PUSH_REMOTE" ] && ! can_push_remote "$PUSH_REMOTE"; then
    warn "Push remote is configured but authentication failed (non-interactive). Set GITHUB_TOKEN or run gh auth login for ${GITHUB_REPO}."
    PUSH_REMOTE=""
fi

APP_PID=""
TUNNEL_PID=""

cleanup() {
    local exit_code="${1:-0}"
    log "Shutting down..."
    [ -n "$TUNNEL_PID" ] && kill "$TUNNEL_PID" 2>/dev/null || true
    [ -n "$APP_PID" ]    && kill "$APP_PID"    2>/dev/null || true
    exit "$exit_code"
}
trap 'cleanup 0' SIGINT SIGTERM

# -----------------------------------------------------------------------------
# Rewrite docs/studio/index.html and push it to GitHub
# -----------------------------------------------------------------------------
update_github_redirect() {
    local DEMO_URL="$1"
    local NOW
    NOW=$(date -u '+%Y-%m-%d %H:%M UTC')

    log "${YELLOW}Updating GitHub Pages studio redirect via git...${NC}"

    mkdir -p "$REPO_DIR/$(dirname "$REDIRECT_FILE_PATH")"
    cat > "$REPO_DIR/$REDIRECT_FILE_PATH" << HTMLEOF
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <!-- DEMO_URL: ${DEMO_URL} -->
    <meta http-equiv="refresh" content="0;url=${DEMO_URL}/studio">
    <title>VeritasGraph Studio - Live Demo</title>
    <style>
        * { margin: 0; padding: 0; box-sizing: border-box; }
        body {
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
            min-height: 100vh;
            display: flex;
            justify-content: center;
            align-items: center;
            background: linear-gradient(135deg, #1e3a8a 0%, #6d28d9 100%);
            color: white;
        }
        .container { text-align: center; padding: 40px; max-width: 520px; }
        h1 { font-size: 2.4rem; margin-bottom: 16px; }
        .sub { font-size: 1.05rem; opacity: 0.85; margin-bottom: 24px; }
        .spinner {
            border: 4px solid rgba(255,255,255,0.3);
            border-top: 4px solid white;
            border-radius: 50%;
            width: 50px; height: 50px;
            animation: spin 1s linear infinite;
            margin: 28px auto;
        }
        @keyframes spin { 0% { transform: rotate(0deg); } 100% { transform: rotate(360deg); } }
        p { font-size: 1.2rem; margin-bottom: 20px; opacity: 0.9; }
        a {
            display: inline-block; color: white;
            background: rgba(255,255,255,0.2); padding: 15px 30px;
            border-radius: 8px; text-decoration: none;
            font-weight: 600; transition: background 0.3s;
        }
        a:hover { background: rgba(255,255,255,0.32); }
        .status {
            margin-top: 30px; padding: 15px;
            background: rgba(255,255,255,0.1);
            border-radius: 8px; font-size: 0.9rem;
        }
    </style>
</head>
<body>
    <div class="container">
        <h1>🧩 VeritasGraph Studio</h1>
        <div class="sub">Build, wire &amp; test GraphRAG agents — live demo</div>
        <div class="spinner"></div>
        <p>Redirecting to the live studio...</p>
        <a href="${DEMO_URL}/studio">Click here if not redirected</a>
        <div class="status">
            <strong>Status:</strong> Server is online<br>
            <small>Last updated: ${NOW}</small>
        </div>
    </div>
    <script>
        setTimeout(function() { window.location.href = "${DEMO_URL}/studio"; }, 2000);
    </script>
</body>
</html>
HTMLEOF

    cd "$REPO_DIR"
    if [ -z "$PUSH_REMOTE" ]; then
        warn "No usable push remote/auth configured. Skipping git push for this run."
        return 0
    fi

    if ! git config user.email > /dev/null 2>&1; then
        git config user.email "veritasgraph@localhost"
        git config user.name "VeritasGraph Auto-Updater"
    fi

    git fetch origin "$GITHUB_BRANCH" 2>/dev/null || true
    local CURRENT_BRANCH
    CURRENT_BRANCH=$(git rev-parse --abbrev-ref HEAD)
    if [ "$CURRENT_BRANCH" != "$GITHUB_BRANCH" ]; then
        git checkout "$GITHUB_BRANCH" 2>/dev/null || git checkout -B "$GITHUB_BRANCH" "origin/$GITHUB_BRANCH"
    fi
    CURRENT_BRANCH=$(git rev-parse --abbrev-ref HEAD)
    if [ "$CURRENT_BRANCH" != "$GITHUB_BRANCH" ]; then
        error "Failed to switch to publish branch '$GITHUB_BRANCH' (current: '$CURRENT_BRANCH')."
        return 1
    fi
    git pull origin "$GITHUB_BRANCH" --rebase --autostash || warn "Initial rebase onto origin/${GITHUB_BRANCH} reported an issue; will retry on push if needed."

    git add -f "$REDIRECT_FILE_PATH"
    if git diff --cached --quiet; then
        log "No change in studio redirect URL, skipping commit."
        return 0
    fi

    git commit -m "🔄 Update studio demo redirect: ${DEMO_URL}/studio"

    # Push exactly the commit we just created, regardless of local branch name.
    # Retry once after a rebase if the remote moved ahead (non-fast-forward),
    # and surface any real error instead of swallowing it.
    local attempt push_output
    for attempt in 1 2; do
        if push_output=$(git push "$PUSH_REMOTE" "HEAD:${GITHUB_BRANCH}" 2>&1); then
            log "${GREEN}✅ Studio redirect updated!${NC}"
            log "${CYAN}📍 Publish branch: ${GITHUB_BRANCH}${NC}"
            log "${CYAN}📍 Stable URL: https://bibinprathap.github.io/VeritasGraph/studio/${NC}"
            log "${CYAN}📍 Current tunnel: ${DEMO_URL}/studio${NC}"
            return 0
        fi

        # Only retry on a rejected (non-fast-forward) push; rebase then loop.
        if [ "$attempt" -eq 1 ] && echo "$push_output" | grep -qiE 'rejected|non-fast-forward|fetch first'; then
            warn "Push rejected (remote moved ahead); rebasing and retrying..."
            if ! git pull origin "$GITHUB_BRANCH" --rebase --autostash; then
                error "Rebase onto origin/${GITHUB_BRANCH} failed; resolve manually."
                return 1
            fi
            continue
        fi
        break
    done

    error "Failed to push studio redirect update:"
    error "$push_output"
    return 1
}

# -----------------------------------------------------------------------------
# Main
# -----------------------------------------------------------------------------
main() {
    log "============================================"
    log "🚀 VeritasGraph Studio - tunnel + Pages sync"
    log "============================================"

    cd "$REPO_DIR"

    # A demo deployment must never fall back to the private database during boot.
    if [[ -L "$HOME/.config/systemd/user/default.target.wants/veritasgraph-public.service" ]]; then
        log "Waiting for the isolated Studio demo..."
        for _ in {1..60}; do
            if curl -fsS --max-time 2 -D - -o /dev/null "http://${STUDIO_HOST}:${STUDIO_PORT}/ready" 2>/dev/null |
                    grep -qi '^x-studio-demo: disposable'; then
                break
            fi
            sleep 1
        done
        curl -fsS --max-time 2 -D - -o /dev/null "http://${STUDIO_HOST}:${STUDIO_PORT}/ready" |
            grep -qi '^x-studio-demo: disposable' || { error "Disposable demo unavailable. Refusing private fallback."; exit 1; }
    elif curl -fsS "http://${STUDIO_HOST}:${STUDIO_PORT}/health" >/dev/null 2>&1; then
        log "studio_api already healthy on ${STUDIO_HOST}:${STUDIO_PORT}; reusing existing instance."
        APP_PID=""
    else
        log "Starting studio_api on ${STUDIO_HOST}:${STUDIO_PORT}..."
        "$UVICORN_BIN" studio_api.main:app \
            --host "$STUDIO_HOST" --port "$STUDIO_PORT" --log-level warning \
            >> "$LOG_FILE" 2>&1 &
        APP_PID=$!
    fi

    # Wait for the server to answer /health (up to ~30s)
    local ready=false
    for _ in $(seq 1 30); do
        if curl -fsS "http://${STUDIO_HOST}:${STUDIO_PORT}/health" >/dev/null 2>&1; then
            ready=true; break
        fi
        if [ -n "$APP_PID" ] && ! kill -0 "$APP_PID" 2>/dev/null; then
            error "studio_api exited during startup. See $LOG_FILE"
            exit 1
        fi
        sleep 1
    done
    if [ "$ready" != true ]; then
        error "studio_api did not become healthy in time."
        cleanup 1
    fi
    log "✅ studio_api is healthy."
    if [ -s "$TOKEN_FILE" ]; then
        log "🔐 Studio API admin token is stored in $TOKEN_FILE (enter it when the UI prompts)."
    fi

    log "Starting Cloudflare tunnel..."
    local LAST_PUBLISHED_URL=""
    while IFS= read -r line; do
        # Strip ANSI escape codes cloudflared injects
        local clean_line
        clean_line=$(printf '%s' "$line" | sed 's/\x1b\[[0-9;]*[mGKHFJl]//g')
        echo "$clean_line" >> "$LOG_FILE"

        if echo "$clean_line" | grep -q "trycloudflare.com"; then
            local TUNNEL_URL
            # Ignore API endpoint noise and capture only real quick tunnel hostnames.
            TUNNEL_URL=$(echo "$clean_line" | grep -oP 'https://[a-zA-Z0-9]+-[a-zA-Z0-9-]+\.trycloudflare\.com' | head -1 || true)
            if [ -n "$TUNNEL_URL" ]; then
                if [ "$TUNNEL_URL" != "$LAST_PUBLISHED_URL" ]; then
                    LAST_PUBLISHED_URL="$TUNNEL_URL"
                    log "✅ Tunnel URL: $TUNNEL_URL"
                    if update_github_redirect "$TUNNEL_URL"; then
                        log "🌐 Studio is live. Press Ctrl+C to stop."
                    else
                        error "GitHub Pages update failed — check token permissions and git config"
                    fi
                fi
            fi
        fi
    done < <(cloudflared tunnel --url "http://${STUDIO_HOST}:${STUDIO_PORT}" 2>&1)

    warn "Cloudflare tunnel exited. Stopping studio_api..."
    cleanup 1
}

main "$@"
