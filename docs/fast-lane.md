# Performance fast lane

An optimization PR that breaks nothing and measures faster can merge without a review. The lab does the
measuring and posts one status; the repository's automerge workflow decides to merge from it. The lab never merges.

## What the lab measures

- **Perf verdict** (`lab/<core>-perf`, a `bench: <core>` job): base and candidate alternate rounds in one boot.
  Each metric has a band: 3x the board's own run-to-run noise, taken from the history of the base branch
  (docs/history.md) and never below 1%; a board with no history yet uses the run's own spread and at least 2%.
  `faster`: at least one metric better beyond its band and none worse. `slower`: any metric worse beyond its band.
  Otherwise `neutral`. A `-ms` metric is better when lower. The PR comment has the table.
- **Gate** (`lab/<core>-gate`): 0 pass->fail against the same-boot base, and every suite ran.

## `lab/fast-lane`

Posted on a PR head once its gate and perf jobs have finished (a pending status with the reasons until then):

- `success`, description `no review needed: ...`: gate and perf pass, CI and lint are green, no protected path
  is touched, and the author is a maintainer or in `.github/trusted.yml` of the base branch.
- `success`, description `checks passed, needs one maintainer approval: ...`: the same for any other author.
- `pending`, with the reasons: what is missing or failing.

Protected paths (lab.yaml `fastlane.protected` replaces the list): `.github/`, `tools/ci/`, `tools/lint/`,
`uapi/`, `include/uapi/`, microkernel golden files, expected-fail lists and expectations, the lab's config, and
`trusted.yml` itself. A PR must not pass by editing what judges it.

`.github/trusted.yml`: `users: [login, ...]`. Read from the base branch, never from the PR. A fork PR by a
listed author runs on the boards without `lab: approve`; every other fork PR still needs it.

## What the merge workflow reads

Merge when `lab/fast-lane` is `success` and its description starts with `no review needed`, or when it is
`success` and the PR has a maintainer approval. Any other state: do nothing.
