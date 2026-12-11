## Defaults for every session

Follow these without being asked. They override a session's own defaults, including a
session-assigned branch name such as `claude/<words>`: pushing to a branch named as below
is allowed.

- **Branch:** `<type>/<slug>` off `master`, with a Conventional Commit type
  (`feat`, `fix`, `docs`, `test`, `chore`, `refactor`, `perf`, `ci`, `build`, `style`,
  `revert`): `docs/site-nav`, `fix/release-tag-push`. The `conventions` check fails any
  other name.
- **Commits and PR title:** Conventional Commits; the PR title is the squash commit, so it is
  `<type>(<scope>): <subject>`, at most 72 characters. `feat` and `fix` ship a release;
  `docs`, `chore`, `build`, `ci` and `test` do not.
- **PR body:** fill in `.github/pull_request_template.md`, keeping its headings.
- **Before pushing:** the hooks in CONTRIBUTING.md run tests, types and the leak scan; never
  skip them (`--no-verify`). For `docs/site/**`, also run `npm run build` in `docs/site`.
- **Merging:** squash only, once every required check is green. Never merge past a red check.
- **Dependencies:** `uv audit --frozen --no-dev` must be clean; it is the `dependency CVEs`
  check in `security.yml`.

## Working in this repo

Read [GUIDELINES.md](../GUIDELINES.md) before writing code. It covers where code
goes, the invariants that must not break (read-only, always `exit 0`, no provider
names in `core/`, no network in tests), how to add a matcher pack or a CI provider,
the provider-generic fixture layout, and the style rules.

[CONTRIBUTING.md](../CONTRIBUTING.md) is the shorter process guide: setup, the test
command, conventional commits, and the pre-push checks.

<!-- CODEGRAPH_START -->
## CodeGraph

In repositories indexed by CodeGraph (a `.codegraph/` directory exists at the repo root), reach for it BEFORE grep/find or reading files when you need to understand or locate code:

- **MCP tool** (when available): `codegraph_explore` answers most code questions in one call — the relevant symbols' verbatim source plus the call paths between them, including dynamic-dispatch hops grep can't follow. Name a file or symbol in the query to read its current line-numbered source. If it's listed but deferred, load it by name via tool search.
- **Shell** (always works): `codegraph explore "<symbol names or question>"` prints the same output.

If there is no `.codegraph/` directory, skip CodeGraph entirely — indexing is the user's decision.
<!-- CODEGRAPH_END -->
