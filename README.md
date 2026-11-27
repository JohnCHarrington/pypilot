# Fork documentation (`docs` branch)

This branch holds documentation for this fork only. It is an orphan branch with
no history in common with the code, so it can never be merged or PR'd upstream
by accident. Code branches (`master`, feature branches) must never contain these
files.

## Layout in a working copy

```
pypilot/            <- any code branch
├── docs/           <- git worktree of this branch (excluded locally)
└── CLAUDE.md       <- symlink to docs/CLAUDE.md (excluded locally)
```

Paths in these docs (for example `docs/agents/issue-tracker.md`) are relative to
the repository root, as seen through that layout.

## Setting it up in a fresh clone

From anywhere in the clone:

```sh
sh -c "$(git show origin/docs:setup-docs-worktree.sh)"
```

or, once the worktree exists, `sh docs/setup-docs-worktree.sh`. It is idempotent.

Commit and push documentation changes from inside `docs/`; `git -C docs push`.

## Cloud sessions

The `pypilot` cloud environment's setup script fetches this branch and runs
`cloud-setup.sh`, which mounts this worktree and installs the latest
`mattpocock-skills` plugin from github.com/mattpocock/skills. Each run logs to
`~/.claude/cloud-setup.log`; check it first if a skill is missing. Change setup by
editing `cloud-setup.sh` here; the environment's own script never needs to change.
