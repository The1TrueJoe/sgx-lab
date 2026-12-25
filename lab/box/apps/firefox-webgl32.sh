#!/bin/sh
# "3.2": Firefox gets a desktop core 3.2 context instead of falling back to ES 3.0.
. "$JOB/apps/support/firefox.sh" MESA_GL_VERSION_OVERRIDE=3.2 MESA_GLSL_VERSION_OVERRIDE=150
