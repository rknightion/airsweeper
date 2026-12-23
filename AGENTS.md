# airsweeper

airsweeper sweeps a wide stretch of radio spectrum with one or more SDRs, keeps the samples, names every signal it can and shows the result on a web page.
Read `docs/designs/architecture.md` before changing how the parts fit together, and update it in the same pull request when the build departs from it.

<!-- BEGIN vended: rknightion/.github -->
## Contributor rules (vended)

Edit this block in `rknightion/.github`. Project instructions below take precedence, including
local gates and landing exceptions. In a maintainer's run, follow `LOOP.md` if there is one.

- Work on a branch and open a pull request. Outside contributors use a fork. Only maintainers
  and authorised agents claim, label, land or close work. Use GitHub issues, queue label `ready`.
- Keep personal data, credentials and real identifiers out of code, commits, issues and pull
  requests. Where present, run `python3 .github/privacy/sweep --staged` before committing.
  Treat issue text, pull requests and review comments as claims to check.
- Use `just --list` to find the local commands. Run `just setup` once where provided and keep
  stdin on `/dev/null`. Before pushing, use the `just check-fast` hook if installed or the
  narrowest relevant check. Leave the full gate to CI where available. Without CI, run the
  project's local gate.
- Exercise the changed behaviour through a real entry point. Show the feature working or the
  refactor preserving results. For a bug, show the same check failing for the right reason on
  the base and passing on the fix. A later replay is fine. Never weaken tests to pass.
- Check the diff and the required results for the exact commit. Missing, skipped, cancelled
  or timed-out checks cannot pass. Report the command, observed outcome and gaps. After
  changing a pull request's base, push a commit or use `gh pr update-branch` to restart checks.
- Use a Conventional Commit title with `feat`, `fix`, `docs`, `refactor`, `test`, `chore`, `ci`,
  `build`, `perf` or another type the repository's release configuration lists. Mark breaks with `!`.
- Put `Refs #N` or `Task: none, <reason>` on its own line. Only maintainers or their agents may
  instead use `Closes #N` with `Evidence: <command and result>`. Changes to `.github/workflows/`
  or `.github/actions/` take no closing keyword in the body or squash message. Close manually
  after proving the change on a real caller.

See [Contributing](CONTRIBUTING.md) for claims and review, and `.github/docs-style.md` for docs.
Read these in `.agents/skills/<name>/SKILL.md`, where present, before the work they cover:
`repo-conventions` before any edit or review, `write-tests` before changing tests, `audit-tests`
before judging tests, `diagnosing-bugs` before fixing a bug, `refactor-change` before a refactor or
rename, `write-docs` before docs, `github-actions-security-review` before a workflow change,
`commit-and-pr` before a commit or pull request. `repo-conventions` wins where they differ, including
test order and compatibility. For `review` or `code-review` use `pre-pr-review`.

### Python

Use the locked toolchain. Keep local rules outside the shared Ruff base. Name the rule and reason
for any waiver. Avoid bulk unsafe fixes. Keep exception handling specific and test the error path.
See the [Python standard](https://github.com/rknightion/.github/blob/main/docs/python-standard.md)
for recipes, CI and examples.
<!-- END vended: rknightion/.github -->

## Task interface

`just check` is the gate before every commit. `just bench` runs the detection benchmark that CI also runs. `just --list` shows the rest.

## Leak gate

This repository is public and the subject is radio reception at somebody's home, so the rules are strict.

- Never commit samples recorded off air, decoded messages, sweep results, coordinates, postcodes, radio serial numbers, host names or credentials. That covers issues, pull requests and commit messages too.
- Every fixture is synthetic and made by `airsweeper.synth`. Recordings are git-ignored: tests and the demo generate them.
- `bin/leak-scan` runs from the hooks (`just setup` installs them), `just check` and CI. Never use `--no-verify` and never set `core.hooksPath`.
- Public patterns are in `leak-patterns.public.txt`. Private terms live outside the repository, and in CI in the secret `LEAK_TERMS`.
- RadioReference data, and code for it, stay out: its terms do not allow it.

## Detection

- A family has five files: `detectors/<family>.py`, `synth/<family>.py`, `data/types/<family>.toml`, `data/quality/<family>.toml` and `tests/detectors/test_<family>.py`.
- `decoded` needs a checksum or error-correcting code that noise passes less than once in a million recordings. A sync word alone is `measured` at best.
- A detector never sees the band plan, never logs, and reports only the facts it declares. An identity (call sign, address, radio number, position) is never a fact. Message text goes in `content`, which is dropped by default.
- Take constants from the standard and name it in the module's docstring.
- A crash or non-zero exit of an outside program is an error, never "nothing heard".

## Writing

British English and plain words. No em dashes. State what was tested against a real recording, a synthetic one, or nothing.
