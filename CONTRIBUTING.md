# Contributing

## Development tools

- [uv](https://docs.astral.sh/uv/) manages the project environment and lockfile.
- [prek](https://prek.j178.dev/) runs Git hooks using
  [.pre-commit-config.yaml](.pre-commit-config.yaml).
- [Poe the Poet](https://poethepoet.natn.io/) runs the tasks in
  [poe.toml](poe.toml).
- [Commitizen](https://commitizen-tools.github.io/commitizen/)
- [Ruff](https://docs.astral.sh/ruff/)
- [Pyrefly](https://pyrefly.org/)
- [actionlint](https://github.com/rhysd/actionlint): optional and separately
  installed for checking GitHub Actions workflows locally; it is not a Python dependency.

Poe, prek, Commitizen, Ruff and Pyrefly are included in the uv `dev` group.

## Set up the checkout

Install Python 3.10 through 3.13 and uv, then run these commands from the
checkout root:

```bash
uv sync --locked --group test --extra viz
uv run --locked prek install --prepare-hooks
```

The installed Git hook shims use the stages declared in
[.pre-commit-config.yaml](.pre-commit-config.yaml). If the checkout uses a
custom `core.hooksPath` or existing Git hooks, inspect that setup before
installing; do not overwrite or remove it without checking.

## Run checks locally

The same Poe tasks are used in the [PR workflow](.github/workflows/pr.yml):

```bash
uv run --locked poe hooks
uv run --locked poe test
```

The hooks task runs the pre-commit stage on all Git-tracked files; stage newly
created files first if they should be included. It runs whitespace and
conflict checks, Ruff and Pyrefly, and checks the lockfile when applicable.
Ruff and other hooks can modify files: review and stage their changes, then
run the checks or commit again. The test task includes the `test` dependency
group and `viz` extra and runs pytest in random order with parallel workers.

During a normal commit, prek checks staged files, while the Ruff and Pyrefly
hooks themselves check `src` and `tests`. The `uv lock` hook may update
`uv.lock` when dependency configuration changes. The configuration also
associates `uv sync --frozen` with the post-checkout and post-merge stages.

To check GitHub Actions workflows locally after installing actionlint:

```bash
actionlint
```

## Pull request checks

The [PR workflow](.github/workflows/pr.yml) runs the hooks and full test suite
in separate jobs on GitHub's PR merge commit with Python 3.12. It also checks
workflow files with actionlint and validates PR commit messages with
Commitizen. Configure the relevant job checks as required in the repository
ruleset or branch protection if they must pass before merging.

## Commit convention

Use [Conventional Commits](https://www.conventionalcommits.org/) for commit
messages, for example `feat: add metrics export` or `fix: handle missing jobs`.
Mark breaking changes with `!`, for example `feat!: change output format`, or
with a `BREAKING CHANGE:` footer. Commitizen uses these messages to determine
version changes and generate changelog entries; changes without a recognized
conventional message may not be reflected in the version or changelog.

The automatic workflow starts a bump only when it finds a `feat`, `fix`, or
breaking change since the current version tag. Other types such as `docs` or
`refactor` alone do not trigger it. For squash merges, ensure the final squash
commit message follows the convention.

The PR workflow checks every commit reachable from the PR head but not the
base using Commitizen. The current Git hook configuration does not validate
commit messages locally. To check existing commits locally, fetch the base
branch and run:

```bash
uv run --locked cz check --rev-range origin/main..HEAD
```

## Automatic version bumps

The [version-bump workflow](.github/workflows/version-bump.yml) runs after a
push to `main`. It first checks every commit since the current version tag
with Commitizen, including squash commits. A validation failure stops the
workflow without creating a tag. If there is a `feat`, `fix`, or breaking
change, it then runs the test suite on the checked-out `main` commit, including
the `viz` extra. Only if the tests pass does Commitizen update the version,
lockfile and changelog and push the bump commit and `v<version>` tag together.
If there are no qualifying commits, no tag is created. Concurrent pushes can
be included in the same bump.

The workflow requires a `v<version>` tag matching the version in
`pyproject.toml` to exist on an ancestor of `main`. For the first release,
create and push that baseline tag on the intended `main` commit before
running the workflow. Commits at or before that tag are not considered for
the next bump.

If a commit message is invalid, inspect the workflow log and coordinate the
correction with collaborators before rewriting shared `main` history. An
authorized user must correct the affected commits after the current version
tag and push the rewritten branch, using any necessary temporary ruleset
bypass. Do not rewrite or move the current version tag. Verify the corrected
range with `uv run --locked cz check --rev-range v<version>..HEAD` before
pushing; use `git push --force-with-lease` rather than an unconditional force
push, then restore protections and confirm the new workflow run succeeds.
History rewriting changes commit IDs and requires collaborators to synchronize
their branches. Check the failure output first: not every validation failure
is caused by an invalid message.

The workflow uses a GitHub App installation token to push the bump commit and
tag. To configure it:

1. Create a GitHub App with repository **Contents: read and write** permission,
   install it only on this repository, and generate a private key.
2. Add the App ID as the repository Actions variable `CIMON_BUMP_APP_ID` and
   the complete private key as the Actions secret `CIMON_BUMP_APP_PRIVATE_KEY`.
   Keep the private key out of the repository and chat.
3. Add the app to the bypass list of every applicable `main` ruleset with
   direct-push bypass permission. Also allow it through any applicable branch
   protection and tag rules. This grants the app the ability to bypass those
   protections, so limit access to its private key.

The workflow creates a repository-scoped token only after the tests pass.
A competing push can cause the atomic push to fail; a later workflow run
processes the updated `main`. The App push triggers another workflow run,
which sees the current commit is already tagged and does nothing. No GitHub
Release is created.

## Creating a pull request

Install the GitHub CLI and authenticate with `gh auth login`. From a cimon Git
checkout, commit your changes on a feature branch, then run:

```bash
gh pr create --template pull_request_template.md
```

The [PR template](.github/pull_request_template.md) must be present on the
repository's default branch. `gh` uses the current branch and guides you
through creating the pull request, offering to push the branch if needed.
Fill in the summary, changes, and validation commands and results.

For squash merges, use a Conventional Commit PR title such as
`feat: add metrics export` so the resulting commit can trigger the automatic
version bump when appropriate.
