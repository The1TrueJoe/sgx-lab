# Captures for the project site

A `capture` job runs real apps on one build (the branch head each night, and each new `v*` release tag), reads
the frames back from the GPU with `swapcap` and publishes stills and a clip as assets of a rolling prerelease,
with a `media.json` manifest the site's build fetches.

Config (lab.yaml):

```yaml
capture:
  core: sgx545
  box: <board>             # needs an x-apps suite (Xorg in a chroot that holds the apps, docs/plugins.md)
  branch: dev
  repo: The1TrueJoe/sgx-lab
  tag: lab-data-media      # assets: <slot>.webp (or .png), clip.webp, media.json
  hour_utc: 3
  slots: [glmark2, jellyfish, supertuxkart, webgl2, clip]
```

Slots are `apps/cap-<slot>.sh` (`lab/box/apps/`, or the site's `apps/`): glmark2 (ideas scene), jellyfish,
supertuxkart (forward renderer), webgl2 (Firefox) at 1280x720, and clip (jellyfish, 640x360, about 8 s). Queue one by
hand: `sgx-lab queue capture --core sgx545 --params '{"cand_sha": "<sha>", "ref": "dev"}'`.

Rules: the fps in a caption is measured before the capture starts (the readback slows the app); a slot with any
GPU timeout, page fault or reset during its run publishes nothing; stills over 3 MB and clips over 4 MB are
skipped; the board is only written in tmpfs. WebP needs `imagemagick` and `webp` on the lab host; without them
stills fall back to PNG and the clip is skipped. `media.json` keeps the last good entry of every slot.
