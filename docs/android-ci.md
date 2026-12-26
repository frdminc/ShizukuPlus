# Android checks on the frdminc fork

PRs targeting `master` or `fleet` run PR Check; `lint-and-build` is skipped when only documentation changed. To test a local commit independently, run `scripts/github-ci-run HEAD` from a checkout containing that commit. The command prints the GitHub status SHA and publishes an immutable `ci/run/integration-…` branch. Use `--dry-run` to inspect the proposed ref. Older source trees get a synthetic child containing the current fork CI and security workflow files. The source commit and submodule revisions stay in that child's history. Managed release-candidate and legacy portability branches retain their own jobs.

GitHub Actions runs the Android checks, and `master` requires `lint-and-build`. Read the `lint-and-build` job on a PR, or the `checks` job on a published `ci/run/` branch. The signing and release workflows also run on GitHub.

## Run a check by hand

A manual run does not satisfy the required check on a PR. Push to the PR or re-run its own PR Check for that.

For a reviewed PR, look up its current test merge SHA and base. The PR must be mergeable. Use the base branch and both SHAs from the same response.

```sh
gh api repos/frdminc/ShizukuPlus/pulls/NUMBER --jq '[.base.ref, .merge_commit_sha, .base.sha]'
gh workflow run pr-check.yml -R frdminc/ShizukuPlus --ref BASE_BRANCH \
  -f source_sha=TEST_MERGE_SHA -f base_sha=BASE_SHA
```

The comparison base must be an ancestor of the revision being tested. For a reviewed routine branch revision, use the SHA printed by the launcher.

```sh
gh workflow run ci-run.yml -R frdminc/ShizukuPlus --ref master -f source_sha=CI_REVISION_SHA
```

The r3480 two-profile canary is a manual [GitHub workflow](https://github.com/frdminc/ShizukuPlus/actions/workflows/profile-canary.yml). The GitHub check starts a clean emulator and verifies the public APK digest before testing signer enrollment, denial, and revocation.
