# jam — Junction for AI Messaging

A Claude Code plugin that lets AI coding agent sessions in different
repositories pass prompts and results to each other. The supported harnesses
are Claude Code — sessions registered with its background session stack,
messaged through the native `SendMessage` — and the Devin CLI, whose persisted
`devin -p` sessions are messaged through `devin -r <id> -p` (D16).

## Read first

- `README.md` — what jam is and the intended architecture.
- `docs/decisions.md` — what was decided, what was rejected, and why. Read it
  before proposing a different design; most alternatives were already weighed.

## How to work

- Official language is **English** for everything in this repo: code,
  comments, docs, commit messages, issues, PRs, and review comments.
  Conversation with the owner may be in their own language.
- Conventional commits. Open PRs as regular (non-draft) PRs, self-assigned,
  and link the issue they close.
- Test: `python3 -m unittest discover -s tests -v`. Stdlib only; write the test
  first and watch it fail. CI runs the same command.
- Validate the manifests: `claude plugin validate --strict .`. It needs the
  Claude Code CLI, so it is a local step and not part of CI.
- Develop with `claude --plugin-dir .` so the working tree is what loads. Do not
  install the plugin into your own settings while developing.
- Code lives in `src/jam/` and is stdlib only. Keep it working on Python 3.9, the
  system `python3` of macOS: no `match`, and no `X | Y` outside annotations
  (`from __future__ import annotations` is in every module).
- `version` lives in `.claude-plugin/plugin.json` only; the marketplace entry
  leaves it out so the two cannot drift.

## Hard rules

- **Install-only.** Installing the plugin must be enough. Nothing outside the
  plugin directory may require a manual edit (settings, PATH, shell config).
  Reason: that is the product promise.
- **No PATH, no hardcoded paths.** The AI learns the CLI location from a
  SessionStart hook that injects the resolved plugin path as
  `additionalContext`, and from the MCP server's `instructions`, which repeat
  that notice without the session id. Reason: the plugin cache path changes
  per version, and this repo is public.
- **Core is stdlib-only and harness/environment-agnostic.** Everything specific
  to a harness or a terminal lives in an adapter. Reason: later harnesses and
  terminals must not touch the core. The adapters are Claude Code and the Devin
  CLI (D16); do not add another harness without a decision record.
- **Wrap, do not replace, what Claude Code already provides** (`claude --bg`,
  `claude agents --json`, `logs`, `attach`, `stop`, `rm`, and `SendMessage`).
  Reason: a custom socket daemon was considered and rejected as a duplicate of
  the native one.
- **Peers, not a hierarchy.** A spawned session is the owner's session like any
  other and may message its ancestors. Do not model parent and child roles in
  the registry or the protocol, and treat peer messages as input, not orders.
  Reason: see D10 in `docs/decisions.md`.
- **Intent is communicated, not enforced.** A spawn `scope` and a `grant` tell a
  session what the owner already allowed; they never change what its tools may
  do, and no text or code may present them as access control. Reason: any
  process of the owner's user can write or forge them (D21).
- **Public repo hygiene.** Never write employer, client, or private repository
  names, usernames, or absolute home paths into any file. Use generic examples.

## State

In-flight state (branch, PR, next action, open questions) lives in Claude
memory, not in this file.
