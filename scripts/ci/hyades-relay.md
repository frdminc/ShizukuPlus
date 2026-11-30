# ShizukuPlus Android CI relay

The relay runs on the trusted scheduler host. Hyades accepts PR builds only when GitHub confirms the head repository is `frdminc/ShizukuPlus`. External forks and PRs with unknown head repositories keep their existing GitHub runner. GitHub holds the source and receives commit statuses. Forgejo runs the pinned workflow in `djbclark/shizukuplus-ci`. The build receives the public source SHA, base SHA and check mode. The scheduler uses its authenticated `gh` CLI and the broker-backed `forgejo-api` client. Install this script from the reviewed fork revision in a directory writable only by its owner. Never execute a PR checkout on the scheduler.

## Enable

1. Finish the pilot and review the exact Forgejo `hyades` controller commit. Install `hyades_relay.py` as an executable in a trusted directory. Use an absolute path for `RELAY` below.
2. Initialize once with `"$RELAY" init --workflow-sha "$REVIEWED_SHA"`. This records the existing PR and branch heads as a baseline. Only subsequent changes enter the queue. The default journal is `~/.local/state/shizukuplus-hyades/relay.sqlite3`. Retain it across upgrades.
3. Register the installed executable under `~/.local/state/fleet-watch/checks.d/64-shizukuplus-hyades.py` and confirm it appears in `fleet-watch checks-d ls`. After proving the live statuses, enable the fork's `SHIZUKUPLUS_HYADES_ANDROID` Actions variable. The default command, `tick`, performs one observation and returns promptly. The existing fleet-watch schedule and failure alerts handle subsequent ticks.
4. Use `"$RELAY" status` to see dispatch state, exact SHAs, Forgejo API run IDs, and verified browser links. `hyades/android-pr` covers the PR head integrated with its recorded master base. `hyades/android-branch` covers the exact pushed branch tree. Dedicated managed-artifact and legacy-portability branches keep their own workflows.

## Pilot and rollback

For an isolated live pilot, before creating the test branch run `"$RELAY" --state-dir "$PILOT_DIR" init --workflow-sha "$REVIEWED_SHA" --only-branch ci/run/hyades-proof`. Use that same state directory for every tick and status read. Publish the green revision, run ticks until its status links to the successful Forgejo run, then repeat with a known-failing revision. To test supersession, move the branch while its dispatched run is still waiting or running. Check both status histories: the obsolete result must never turn either revision green. Do not operate parallel journals over the same production refs.

To roll back, create `~/.local/state/shizukuplus-hyades/paused` first and restore the fork's GitHub checks using its workflow switch. The relay finishes observing an active run and baselines changes arriving while paused. Resume by selecting the Hyades workflow route and removing the pause file. The original GitHub workflow can also be dispatched manually as documented in its workflow description.

A dispatch intent is committed before sending it. On an interrupted call the relay looks for exactly one newer matching Forgejo run. An unmatched intent or missing run holds the queue and gets fleet-watch's normal failure alert. Inspect the journal and Forgejo before any manual recovery. Never reset the journal to retry a possibly accepted dispatch. A changed controller SHA stops new submissions until the new workflow has been reviewed. After review, use `"$RELAY" repin --workflow-sha "$REVIEWED_SHA"` to adopt it for subsequent dispatches. Active runs retain their original pin.
