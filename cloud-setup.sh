#!/bin/sh
# Setup for Claude Code cloud sessions on the "pypilot" environment. The
# environment's setup script fetches this branch and runs this file before
# Claude starts. Nothing here may fail the session start, so every step is
# allowed to fail and only warns.
#
# Every step's full output goes to $log, so a failure can be diagnosed from
# inside the session: cat ~/.claude/cloud-setup.log
log="$HOME/.claude/cloud-setup.log"
mkdir -p "$(dirname "$log")" 2>/dev/null
echo "=== cloud-setup $(date -u '+%Y-%m-%dT%H:%M:%SZ')" >>"$log" 2>/dev/null || log=/dev/null

warn() {
    echo "cloud-setup: $*"
    echo "WARNING: $*" >>"$log"
}

root=$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")
cd "$root" || exit 0

# 1. Mount the docs branch at docs/ and link CLAUDE.md
sh -c "$(git show origin/docs:setup-docs-worktree.sh)" >>"$log" 2>&1 \
    || warn "docs worktree skipped"

# 2. Latest Matt Pocock skills, straight from the upstream marketplace (needs github.com).
# The setup script runs a plain sh, which doesn't read /etc/profile.d, so the
# claude CLI is usually not on PATH here; look in its known install locations.
claude=$(command -v claude 2>/dev/null)
for candidate in /opt/claude-code/bin/claude /opt/node22/bin/claude "$HOME/.local/bin/claude"; do
    [ -n "$claude" ] && break
    [ -x "$candidate" ] && claude=$candidate
done
if [ -z "$claude" ]; then
    warn "claude CLI not found; Matt Pocock skills not installed (PATH=$PATH)"
else
    echo "using $claude" >>"$log"
    "$claude" plugin marketplace add mattpocock/skills >>"$log" 2>&1 \
        || "$claude" plugin marketplace update mattpocock >>"$log" 2>&1 \
        || warn "mattpocock marketplace unavailable, see $log"
    "$claude" plugin install mattpocock-skills@mattpocock >>"$log" 2>&1 \
        || warn "mattpocock-skills install failed, see $log"
fi
exit 0
