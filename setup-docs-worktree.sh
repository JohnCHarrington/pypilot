#!/bin/sh
# Check out the fork-only `docs` branch as a worktree at docs/ and link CLAUDE.md
# into the repository root, without either appearing in code branches.
# Run from the repository root. Safe to run repeatedly.
set -e
# the main checkout, even when run from inside the docs/ worktree
root=$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")
cd "$root"

git fetch -q origin docs:refs/remotes/origin/docs 2>/dev/null || true

if [ ! -e docs/.git ]; then
    if git show-ref -q --verify refs/heads/docs; then
        git worktree add -q docs docs
    else
        # --track refuses origin/docs in single-branch clones, so set the upstream by hand
        git worktree add -q -b docs docs origin/docs
    fi
fi
git config branch.docs.remote origin
git config branch.docs.merge refs/heads/docs

[ -e CLAUDE.md ] || ln -s docs/CLAUDE.md CLAUDE.md

exclude=$(git rev-parse --git-path info/exclude)
mkdir -p "$(dirname "$exclude")"
for p in /docs/ /docs /CLAUDE.md; do
    grep -qxF "$p" "$exclude" 2>/dev/null || echo "$p" >> "$exclude"
done
