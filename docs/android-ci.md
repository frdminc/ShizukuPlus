# Android checks on the frdminc fork

PRs targeting `master` or `fleet` keep the existing GitHub path filters. To test a local commit independently, run `scripts/github-ci-run HEAD` from a checkout containing that commit. The command prints the GitHub status SHA and publishes an immutable `ci/run/integration-…` branch. Use `--dry-run` to inspect the proposed ref. Older source trees get a synthetic child containing the current fork CI and security workflow files. The source commit and submodule revisions stay in that child's history. Managed release-candidate and legacy portability branches retain their own jobs.

With the repository Actions variable `SHIZUKUPLUS_HYADES_ANDROID` set to `true`, the automatic GitHub Gradle jobs are skipped for routine CI branches and PRs from this same repository. Outside PRs and PRs with unknown source repository continue through the existing GitHub runner. Read `hyades/android-pr` on a master PR head, `hyades/android-fleet-pr` on a fleet PR head, or `hyades/android-branch` on the pushed SHA for the build result and Forgejo link. A skipped GitHub job is only a receipt. Before a cutover, verify that a passing run, a failed run, and an obsolete revision all get their correct status. The signing and release workflows continue on GitHub.

## Run the GitHub fallback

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

To restore automatic GitHub checks, set `SHIZUKUPLUS_HYADES_ANDROID` to `false` and pause new Forgejo dispatches using the relay's pause file. Keep the scheduled relay running so it can verify GitHub results and post the required status. For existing PRs, dispatch the fallback on their current test merge and base as shown above. A missing result blocks a merge into `master`. See the [relay operations guide](../scripts/ci/hyades-relay.md).

The [Forgejo mirror](https://forgejo.mit.edu/djbclark/shizukuplus-ci) keeps its trusted workflow on `hyades` and exact source refs at `refs/mirrors/github/master` and `refs/mirrors/github/fleet`. The scheduler runs `scripts/ci/hyades_mirror.py` independently of the build relay. It verifies both tips after each update.

The r3480 two-profile canary is a manual [GitHub workflow](https://github.com/frdminc/ShizukuPlus/actions/workflows/profile-canary.yml). The [Hyades probe](https://forgejo.mit.edu/djbclark/shizukuplus-ci/actions/runs/1) found no KVM device. The GitHub check starts a clean emulator and verifies the public APK digest before testing signer enrollment, denial, and revocation.

The Hyades workflow verifies that the build JVM loads the loopback shim before it starts Gradle.
