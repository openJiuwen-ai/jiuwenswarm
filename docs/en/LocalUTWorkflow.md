# Local UT and PR Workflow

> **Goal**: Describe the full path from writing code to a PR that passes CI, for developers contributing to JiuwenSwarm.
>
> **Chinese version:** [本地 UT 与 PR 提交流程](../zh/本地UT与PR提交流程.md)

---

## 1. Overview

Before you open a PR, run the full unit test (UT) suite locally until it passes, then upload the test record (the "evidence") to your fork. The CI pipeline reads that evidence and checks that the code you submitted really passed the full suite.

```mermaid
flowchart TD
    A[Prepare the environment] --> B[Develop and commit locally]
    B --> C[Run the full UT suite locally]
    C --> D{All passed?}
    D -- No --> E[Fix and commit]
    E --> F[Rerun the failed tests]
    F --> C
    D -- Yes --> G[Evidence is generated]
    G --> H[Upload evidence and push code]
    H --> I[Create or update the PR]
    I --> J{CI verifies the evidence}
    J -- Pass --> K[Review and merge]
    J -- Fail --> C
```

Three rules to remember:

- **Commit first, then test**: tests read committed code only, and refuse to run while the working tree has uncommitted changes.
- **Evidence first, then code**: the publish command already uses this order. Do not push by hand beforehand, or CI may start before the evidence exists.
- **New code needs a new run**: any new commit invalidates earlier evidence, including review fixes, rebases, and amends.

> ⚠️ **Note**: Evidence checking goes live in two stages. While observing, CI only logs the result and still runs the existing UT job. Once enforced, a failed check blocks the merge. The pipeline configuration determines the current stage.

## 2. Prepare the Environment

You only need to do this once.

### 2.1 Requirements

| Tool | Requirement |
|------|-------------|
| Git | 2.38 or later |
| Python | 3.11 to 3.14, managed with `uv` |
| Docker | At least 7 GiB of usable memory; configure Docker Desktop with 8 GiB or more |
| Disk | At least 16 GiB free on the Docker virtual disk |
| Windows | Run every command in this guide inside WSL2 |

### 2.2 Configure the Repository

`origin` points to your own fork and `upstream` to the official repository:

```bash
git clone https://gitcode.com/<your-account>/<your-fork>.git jiuwenswarm
cd jiuwenswarm
git remote add upstream https://gitcode.com/openJiuwen/jiuwenswarm.git
uv sync
source .venv/bin/activate
export PYTHONPATH=.:$PYTHONPATH
```

> ⚠️ **Note**: `origin` must be an HTTPS URL ending in `.git`, as shown above. The evidence records the fork URL and CI compares it literally with the HTTPS form, so an SSH URL fails the check. CI must also be able to read your fork.

### 2.3 Test Image

Tests run in a Docker container so that every developer has the same environment. You do not need to prepare the image: the first test run builds it from the [`Dockerfile`](../../.agents/skills/local-ut/assets/Dockerfile) in this repository, and later runs reuse it. It is rebuilt only when the Dockerfile changes.

The build needs access to Docker Hub, deb.debian.org, and PyPI. On a restricted network, configure a registry mirror or proxy for Docker first.

> ❌ **Do not** edit the Dockerfile or [`policy.json`](../../scripts/local_ut/policy.json) to get a pass. CI checks both against the target branch and rejects evidence that differs.

### 2.4 Check the Environment

All later commands use the same script, so set a variable first:

```bash
UT=.agents/skills/local-ut/scripts/local_ut.py
```

Once your feature branch has a commit, run the check:

```bash
python "$UT" check
```

You are ready when `gate_ready` is `true`. Otherwise `problems` lists everything to resolve at once.

## 3. Develop and Commit

Create a branch from the latest `develop`:

```bash
git fetch upstream
git checkout -b feature/your-feature-name upstream/develop
```

While developing, run related tests directly with pytest:

```bash
uv run pytest tests/unit_tests/path/test_example.py --no-cov
```

You can also run only the affected tests in the standard container. This is for your own checking and never produces evidence:

```bash
python "$UT" run --scope affected
```

Features and bug fixes should come with tests. Commit locally when done, but **do not push yet**:

```bash
git add <files-you-changed>
git commit -m "feat(scope): describe your change"
```

## 4. Run the Full UT Suite

```bash
python "$UT" run --scope full
```

A run takes about 25 minutes, and longer the first time because the image is built and dependencies are downloaded. Tests run in an isolated container on your commit merged with the latest `develop`, so your local setup does not affect them.

Check the output at the end:

- `PASSED` and `Gate evidence: True`: the evidence is ready. Continue with [Upload Evidence and Push Code](#6-upload-evidence-and-push-code).
- `NOT PASSED`: fix the failures as described in the next section.

The `Directory:` line shows the result directory, which later commands need.

## 5. Fix Failing Tests

Resolve UT failures locally until the full suite passes. Do not leave them for CI.

### 5.1 Inspect the Failures

The result directory contains:

| File | Content |
|------|---------|
| `failures.json` | Every failed test with the first line of its error |
| `failed-files.txt` | Test files that contain failures, used for reruns |
| `execution.log` or `execution.log.gz` | Full log and stack traces |

`INCOMPLETE` in the output means some tests never ran, usually because memory ran out or a test file failed to import. Resolve that first and run the full suite again.

### 5.2 Find Out Whether Your Change Caused It

Run the same tests on `develop` without your change:

```bash
python "$UT" run --scope files --at-base --files-from <result-directory>/failed-files.txt
```

If the list contains test files you added, delete those lines first, because the baseline does not have them.

- **Passes on the baseline, fails on your branch**: your change caused it. Fix the root cause.
- **Fails on the baseline too**: this is an existing problem, but it still blocks you. Check whether `develop` already has a fix; if not, fix it in a separate commit and mention it in the PR.
- **Fails intermittently**: look for a race or for tests affecting each other. A passing rerun is not a fix.

> ❌ **Do not** delete or skip tests, loosen assertions, or extend timeouts to get a pass.

### 5.3 Commit the Fix and Rerun

Commit the fix first, then rerun the failed tests:

```bash
git add <fixed-files>
git commit -m "fix(scope): describe the fix"
python "$UT" run --scope files --files-from <result-directory>/failed-files.txt
```

When they pass, **run the full suite from section 4 again**. Only a passing full run generates evidence. If new failures appear, repeat this section.

## 6. Upload Evidence and Push Code

```bash
python "$UT" publish <passing-result-directory>
```

The command does not rerun any tests. It does two things in order:

1. Appends the evidence to the `ut-evidence` branch of your fork.
2. Pushes the tested commit to the feature branch of the same name on your fork.

The evidence contains the test report, test list, dependency list, and run log, and is as visible as your fork. Make sure your tests do not print sensitive information before uploading. The `ut-evidence` branch only stores evidence: do not edit or delete it, and do not open a PR from it.

## 7. Create the PR

On GitCode, open a PR from your feature branch to `develop` in `openJiuwen/jiuwenswarm`. Fill in the template and state the passed count, skipped count, and tested commit of the full run in the test results.

When targeting `dev-stable`, create your branch from `upstream/dev-stable` and add `--target dev-stable` to the `check` and `run` commands.

### 7.1 Update an Existing PR

Addressing review comments or resolving conflicts changes the code, so repeat the flow: commit locally → full UT → upload evidence and push.

After a rebase or amend, `publish` cannot push the code because the histories differ. The evidence has already been uploaded at that point. Make sure the remote branch has no commits from others, then run:

```bash
git push --force-with-lease origin <branch-name>
```

## 8. How CI Verifies the Evidence

CI reads the evidence from your fork and passes only when all of these hold:

- The tested commit is the latest commit of the PR, and the fork URL and target branch match.
- The test image's Dockerfile and the test framework match the target branch, and the full `tests/unit_tests` suite ran.
- There are no failures or errors, every test ran, and the report is unmodified.
- The evidence is within its 90-day validity.
- The `develop` baseline used for the run was superseded by a later merge no more than 24 hours ago, and the PR has no conflict with the latest `develop`.

You therefore do not need to rerun as soon as `develop` moves; the evidence stays valid for 24 hours.

A PR that changes `scripts/local_ut/` cannot pass on evidence. CI runs the full UT suite instead.

## 9. Troubleshooting

| Symptom | What to do |
|---------|------------|
| `Working tree is not clean` | Commit your changes before running |
| `ut_runner_image failed` | The image build failed, usually because of the network; see [2.3](#23-test-image) |
| `Runner image was not built from the approved Dockerfile` | Revert changes to the Dockerfile, or rebase onto the latest `develop` |
| `a full run needs 7` (GiB) | Stop other containers that use memory, or give Docker more |
| `HEAD changed after the full run` | You committed after testing; run the full suite again |
| `origin differs from the fork recorded in the evidence` | The `origin` URL changed after testing; restore it, or run the full suite again |
| CI reports `No evidence for this PR source` | The latest commit has no evidence. Run the full suite, upload, then retrigger CI |
| CI reports `superseded ... ago` | The baseline is more than 24 hours behind; run the full suite and upload again |
| CI reports `no longer merges cleanly` | The PR conflicts with the latest `develop`; resolve it, then run the full suite and upload again |
| CI reports `does not match the current PR inputs` | Usually a fork URL mismatch; check `origin` against [2.2](#22-configure-the-repository) |

Uploading evidence does not retrigger CI. If the code was already pushed and CI failed for lack of evidence, retry the pipeline by hand after uploading.

## 10. Related Documents

- With an AI coding assistant, you can ask it to follow the [`local-ut` skill](../../.agents/skills/local-ut/SKILL.md) for sections 4 to 6.
- Evidence format, Dockerfile maintenance, and CI integration: [`scripts/local_ut/README.md`](../../scripts/local_ut/README.md).
- Test layers and conventions: [Testing Guide](../../TESTING.md).
- Commit conventions and review process: [Contributing Guide](Contributing.md).

---

## Back to Navigation

- [Back to documentation home](../README_EN.md)
- [Back to project home](../../README.md)
