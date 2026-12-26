# Perf history of the base branch

The lab benches each merged commit of the base branch (`dev`) once, on one board, and publishes the medians as a
public JSON asset, so the project site can draw a speed history without anyone running anything by hand.

Config (lab.yaml):

```yaml
history:
  core: sgx545            # which core's history this is
  box: <board>              # the one board every point is measured on (points on different boards do not compare)
  branch: dev
  scan_commits: 10        # how many recent commits the poller looks at; older ones are never back-filled
  rounds: 5
  repo: The1TrueJoe/sgx-lab   # where the asset is published (a rolling prerelease, tag lab-data)
  tag: lab-data
```

The poller queues one single-kit bench job (`history: true`) at a time, newest commit first, for commits that
have no point yet. A commit whose CI build never appears, or whose job fails, is tried twice, an hour apart.
A finished job adds a point and uploads `perf-<core>.json`; the URL is
`https://github.com/<repo>/releases/download/<tag>/perf-<core>.json`.

Shape:

```json
{"generated": "ISO", "core": "sgx545", "board": "a CE5300 board",
 "metrics": [{"id": "micro-fill", "label": "Fill, 720x480", "unit": "fps", "better": "higher"}],
 "points": [{"sha": "abcd1234", "date": "ISO", "pr": 761, "branch": "dev",
             "values": {"micro-fill": 484.7}, "spread": {"micro-fill": 1.2}, "n": {"micro-fill": 5},
             "quiet": true, "rounds": 5}]}
```

`values` are medians over the rounds, `spread` the interquartile range, `quiet` whether the board's own services
were stopped or the run was SCHED_FIFO (docs/plugins.md, bench_quiet). Nothing in the file names a board or an
address; `board` is the inventory's public name. Points are sorted by commit date.
