# Nightly regression check and bisect

lab.yaml: `regress: {core, box, branch: dev, repo, hour_utc: 4, gap_hours: 20, rounds: 5, max_steps: 8, revert: true}`.
`box` is the board the perf history is measured on (docs/history.md).

Once a day, after `hour_utc`, the newest history point is compared with the newest point at least `gap_hours`
older. A metric worse beyond its band (3x the board's own noise, at least 1%) starts a bisect over the commits
between the two points. Each step queues one A/B job (`sgx-lab ab`) of the known-good commit against the middle
one and keeps the half the slowdown is in; 8 steps cover 256 commits. State: `sgx-lab` gh key `regress:<core>`.

The culprit gets one issue (before/after table, every step, the PR that merged it) and a draft revert PR through
GitHub's `revertPullRequest`. The lab never merges: a revert waits for a person. If the token cannot open the PR,
the issue says so and gives the `git revert` command. A bisect that ends without a clear half (a step errored)
reports the narrowed range instead of a single commit.
