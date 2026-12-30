# GitHub integration

## Triggers

The poller reads open PRs every `poll_secs` (120) through the REST API. No inbound webhooks: the lab host
needs no public address.

| Label | Job | Status context |
|---|---|---|
| `gate: <core>` (e.g. `gate: sgx545`) | gate on a board with that core | `lab/<core>-gate` |
| `bench: <core>` | bench | `lab/<core>-perf` |
| `smoke: <core>` | smoke | `lab/<core>-smoke` |
| `lab: approve` (`approve_label`) | a maintainer's go-ahead for a fork PR (below) | |

Labels can come from a person or from a workflow (a bot that adds `gate: <core>` when a change can affect
that core); the trust rule below is the same either way. `gate: waived` (`waive_label`) is a maintainer's
waiver: the PR gets no gate or bench job and no `lab/<core>-gate` status. Other labels are ignored.

Each poll also looks at the PRs of queued and running jobs (from the open-PR list it already fetched; one
extra GET only for a PR that is not on it). A queued or waiting job whose PR is merged, closed or waived is
cancelled with the phase "PR merged/closed/waived", and the scheduler checks again before it starts one on
a board. A job already running is never cut short; its result is dropped (nothing posted). Jobs with no PR
(nightly regress, `queue` by hand) are not touched.

The lab acts only on cores in `live_cores`; a core is added once it has run end to end on its board.
One job per head commit, job type and core; a new push cancels jobs still queued for the old head. Jobs can
also be queued through the MCP (`queue_job`; `params.post_status: true` posts the status for that commit).

## Skipping a gate the output diff answers

With `diff_skip` in lab.yaml (per core), a `gate: <core>` label on a PR whose every file is on the core's
`paths` list (and not on `paths_not`) is checked against the repository's drm-shim output diff before a job is
queued. If the diff workflow's run on that head finished green and its `result.json` (`{"differ": [...]}`, in
the named artifact) lists nothing for the core, the lab posts `success` to `lab/<core>-gate` with the text
"skipped: <CORE> output identical" and the diff run as the target URL, and queues no gate. While the diff run is
still going the lab waits (up to `wait_min`, default 130). It never skips, and queues the gate, when: the diff
run is missing, failed or cancelled; its result is missing, unreadable or lists the core; any file is not
covered (kernel, microkernel, winsys, the diff harness and its workflow, expectation lists, anything unlisted);
the PR is not a branch in the repository (a fork's diff runs the fork's harness); or the check itself errors.
The perf run a gate brings with it (`bench_with_gate`) still queues.

```yaml
diff_skip:
  sgx545:
    workflow: .github/workflows/driver-diff.yml
    artifact: diff-result
    paths: ["mesa/src/sgx/**", "mesa/src/gallium/drivers/sgx/**", "**/*.md"]
    paths_not: ["mesa/src/gallium/drivers/sgx/ci/**"]
```

## Results

- `pending` when queued (or "waiting for a maintainer's lab: approve"), then `success`, `failure` or `error`;
  a gate is `error` when any of its lists has no results (did not run, or no case passed on either kit)
  with a one-line description ("61933 cases: 0 pass→fail, 29 fail→pass").
- One PR comment per finished job: the case table and stable regressions, or the perf table with change and
  noise per metric. The status's target URL points at that comment (the lab's own logs are on a private LAN).
- Public text names the core and the SoC only ("SGX545 on a CE5300 board"). `lab/report.py` scrubs the site's
  private words, board names, lock names, MAC and IP addresses and `.local` names, and refuses to post if
  anything is left.

## Who can make the lab run code

A PR's artifacts run on the boards (never on the lab host). The lab queues a labeled PR when:

- its author is in `maintainers`, or
- its branch is in the repository itself (only collaborators can push there), or
- for a fork PR: a person applied the `gate:`, `bench:` or `smoke:` label, and that person has write, maintain
  or admin permission or is in `allow_authors`; or such a person with write access applied `lab: approve`.
  Who applied a label is read from the issue's events, and a label a bot applied last never counts: CI
  labels fork PRs with the gates their changes need, and that alone runs nothing. The PR then shows a
  pending status that waits for `lab: approve`. The lab removes `lab: approve` after queueing, so an
  approval covers one head commit.

Each job is keyed on (PR, head commit, job type, core): a label removed and added again, by a person or a
bot, never runs the same head twice. The poller never reads commit statuses: a `pending` lab/* status that a CI workflow posts
(so the requirement shows before the lab runs) never counts as queued; only the lab's own job records do.

## When a run fails or gets stuck

A status never stays `pending` for good: a job that fails, runs past its board's `max_job_hours`, finds no free
board within `wait_box_hours` (default 8), or is cut off by a lab restart posts `error`. A maintainer re-runs
the head's finished jobs by adding `lab: rerun` (a person with write access; the lab removes it at once). A new
push runs again by itself.

Do not register the lab host as a self-hosted runner for a public repository.

## Rate

One `GET /pulls` per poll, plus a few calls per new labeled head (issue events for forks, run lookups,
artifact downloads), and a status and comment per job: a few hundred calls a day.
