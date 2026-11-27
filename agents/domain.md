# Domain Docs

How the engineering skills should consume this repo's domain documentation when exploring the codebase.

## Where the docs live

This repo is a fork, and its documentation must never reach upstream. All of it lives on the
orphan `docs` branch, checked out as a worktree at `docs/` (see `docs/README.md`). Code branches
never contain these files.

- **Glossary**: `docs/CONTEXT.md`
- **ADRs**: `docs/adr/`
- **Agent instructions**: `docs/CLAUDE.md` (the root `CLAUDE.md` is a local symlink to it)

**Never create or edit `CONTEXT.md`, `CONTEXT-MAP.md`, `CLAUDE.md`, an ADR or any other
documentation at the repo root or anywhere outside `docs/`.** When a skill (such as
`/domain-modeling`) says "create `CONTEXT.md` at the repo root" or "write to `docs/adr/`", write
into `docs/` instead, then commit and push from inside the worktree: `git -C docs commit` and
`git -C docs push`. Never commit documentation on a code branch.

## Before exploring, read these

- **`docs/CONTEXT.md`**: the glossary.
- **`docs/adr/`**: read ADRs that touch the area you're about to work in.

If any of these files don't exist, **proceed silently**. Don't flag their absence; don't suggest creating them upfront. The `/domain-modeling` skill (reached via `/grill-with-docs` and `/improve-codebase-architecture`) creates them lazily when terms or decisions actually get resolved.

## File structure

Single-context:

```
pypilot/                 <- code branch
├── CLAUDE.md            <- symlink to docs/CLAUDE.md, not committed
└── docs/                <- `docs` branch worktree, not committed to code branches
    ├── CLAUDE.md
    ├── CONTEXT.md
    ├── adr/
    │   └── 0001-<decision>.md
    ├── agents/
    └── <design docs, e.g. n2k-control.md>
```

## Use the glossary's vocabulary

When your output names a domain concept (in an issue title, a refactor proposal, a hypothesis, a test name), use the term as defined in `docs/CONTEXT.md`. Don't drift to synonyms the glossary explicitly avoids.

If the concept you need isn't in the glossary yet, that's a signal: either you're inventing language the project doesn't use (reconsider) or there's a real gap (note it for `/domain-modeling`).

## Flag ADR conflicts

If your output contradicts an existing ADR, surface it explicitly rather than silently overriding:

> _Contradicts ADR-0007 (event-sourced orders), but worth reopening because…_
