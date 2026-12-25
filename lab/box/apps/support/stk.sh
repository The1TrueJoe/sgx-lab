# stk.sh MODE (sourced by stk-*.sh): SuperTuxKart 1.4, four karts on lighthouse, three AI laps, no input.
# MODE fwd = forward renderer, def = deferred (dynamic lights), ibl = deferred with full IBL.
# The deferred renderer compiles shaders for ~230 s before the race: give it a long window.
. "$JOB/apps/support/lib.sh"
c=$HOME/.config/supertuxkart/config-0.10; mkdir -p "$c"
case $1 in
	fwd) sed 's/enable_dynamic_lights="[a-z]*"/enable_dynamic_lights="false"/' "$S/stk-config.xml" > "$c/config.xml" ;;
	def) sed 's/enable_dynamic_lights="[a-z]*"/enable_dynamic_lights="true"/' "$S/stk-config.xml" > "$c/config.xml" ;;
	ibl) sed -e 's/enable_dynamic_lights="[a-z]*"/enable_dynamic_lights="true"/' -e 's/Degraded_IBL="true"/Degraded_IBL="false"/' "$S/stk-config.xml" > "$c/config.xml" ;;
esac
fps_run "$2" 20 supertuxkart --profile-laps=3 --track=lighthouse --numkarts=4 --screensize=854x480 --fullscreen
