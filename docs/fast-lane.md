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

`bench_with_gate: true` in lab.yaml queues the perf job for every PR that gets a gate label, so the verdict
exists without anyone asking; `lab/<core>-perf` is then informational unless the PR carries `bench: <core>`
(required-gates only waits for runs a label asks for).

## What the merge workflow reads

The repository's `tools/ci/automerge.py` (powervr_sgx #783 and #784): into `dev`, `lab/fast-lane` is `success`, its
description starts with `no review needed`, a maintainer's account posted it, the author is a maintainer or in
`.github/trusted.yml`, and no protected path changed (the same list as `fastlane.PROTECTED`). Any other state:
the existing rules.

## Fork approvals

A fork's code runs on a board only for an author in the base branch's `.github/trusted.yml` or after a person
with write access applied `lab: approve` (or the job's own label). The approval counts only if the head commit
already had a CI run when the label went on (`poller.head_first_seen`): a push between a maintainer's review and
the lab's poll never rides on it. The lab takes `lab: approve` off when it queues the jobs, so each new push
needs a fresh one. A label a bot applied never approves.
