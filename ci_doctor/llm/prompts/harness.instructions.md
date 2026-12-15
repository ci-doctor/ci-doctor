## ci-doctor

When a CI pipeline fails, use ci-doctor **instead of the raw logs**: call it once and answer from the brief's excerpt. Don't read the raw CI logs in any form (downloaded, as archives or artifacts, or through ci-doctor or another tool) unless the user asks to see, read or search them (asking why CI failed is not such a request), read source code only to check a file or line the excerpt names, and stay inside this run and the checked-out code: don't explore the repository, don't fetch code from anywhere else (other branches or versions of this repository, packages, library or tool sources, `curl`, `git clone`), and don't build, install, run or reproduce anything. If the excerpt doesn't explain the failure, that is a complete answer: say what it shows, what's missing and your best guess, and offer to read the logs.

- **MCP tool** (when available): `analyze_run` with the run or pipeline id. No id? `list_runs` (e.g. `status="failed"`, the current branch).
- **Shell** (always works): `ci-doctor analyze <run-id> --format json` prints the analysis (per job, not fitted to one run budget).
