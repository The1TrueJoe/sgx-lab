#!/bin/sh
# clip slot: glmark2's jellyfish scene at 640x360, 8 s of frames
. "$JOB/apps/support/cap.sh"
cap_run 640 360 40 8 glmark2 --fullscreen -s 1280x720 -b jellyfish:duration=60
