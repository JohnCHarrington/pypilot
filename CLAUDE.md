## Fork documentation

This repo is a fork of pypilot/pypilot, and none of the fork's documentation may ever reach
upstream. Every doc (this file, the glossary, ADRs, design docs, agent config) lives on the orphan
`docs` branch, checked out as a worktree at `docs/`. The root `CLAUDE.md` is a local symlink to
`docs/CLAUDE.md`.

- Write documentation only inside `docs/`, then commit and push it from there
  (`git -C docs commit`, `git -C docs push`).
- Never commit documentation on a code branch. That includes a `CLAUDE.md`, a `GLOSSARY.md` or a
  `docs/` path.
- If `docs/` is missing, run `sh -c "$(git show origin/docs:setup-docs-worktree.sh)"`.

## Agent skills

### Issue tracker

Issues are tracked in GitHub Issues for JohnCHarrington/pypilot (via the `gh` CLI). See `docs/agents/issue-tracker.md`.

### Triage labels

Default labels: needs-triage, needs-info, ready-for-agent, ready-for-human, wontfix. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: glossary at `docs/GLOSSARY.md`, ADRs in `docs/adr/`, both on the `docs` branch. See `docs/agents/domain.md`.

The glossary is `GLOSSARY.md`, never `CONTEXT.md`. When a skill refers to `CONTEXT.md`, use `docs/GLOSSARY.md`.
