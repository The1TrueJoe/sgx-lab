#!/bin/sh
# jellyfish slot: glmark2's jellyfish scene at 1280x720
. "$JOB/apps/support/cap.sh"
cap_run 1280 720 40 8 glmark2 --fullscreen -s 1280x720 -b jellyfish:duration=60
