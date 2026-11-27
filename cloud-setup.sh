#!/bin/sh
# Setup for Claude Code cloud sessions on the "pypilot" environment. The
# environment's setup script fetches this branch and runs this file before
# Claude starts. Nothing here may fail the session start, so every step is
# allowed to fail and only warns.
root=$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")
cd "$root" || exit 0

# 1. Mount the docs branch at docs/ and link CLAUDE.md
sh -c "$(git show origin/docs:setup-docs-worktree.sh)" || echo "cloud-setup: docs worktree skipped"

# 2. Latest Matt Pocock skills, straight from the upstream marketplace (needs github.com)
if command -v claude >/dev/null 2>&1; then
    claude plugin marketplace add mattpocock/skills >/dev/null 2>&1 \
        || claude plugin marketplace update mattpocock >/dev/null 2>&1 \
        || echo "cloud-setup: mattpocock marketplace unavailable"
    claude plugin install mattpocock-skills@mattpocock >/dev/null 2>&1 \
        || echo "cloud-setup: mattpocock-skills install skipped"
fi
exit 0
