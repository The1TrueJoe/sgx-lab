#!/bin/sh
# supertuxkart slot: SuperTuxKart 1.4 forward renderer, 1280x720, captured after the track has loaded
. "$JOB/apps/support/lib.sh"
c=$HOME/.config/supertuxkart/config-0.10; mkdir -p "$c"
sed 's/enable_dynamic_lights="[a-z]*"/enable_dynamic_lights="false"/' "$S/stk-config.xml" > "$c/config.xml"
CAP_SKIP=20
. "$JOB/apps/support/cap.sh"
cap_run 1280 720 150 6 supertuxkart --profile-laps=3 --track=lighthouse --numkarts=4 --screensize=1280x720 --fullscreen
