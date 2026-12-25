#!/bin/sh
# stage-artifact.sh REPO RUN_ID ARTIFACT: copy a GitHub Actions artifact into the lab's artifact cache,
# using the gh login of the machine this runs on. The lab then uses it without a token of its own
# (jobs name the run: params.runs.<role>.<side> or cand_run/base_run). The zip streams through; nothing
# is written here. Env: SGXLAB_SSH (user@lab-host), SGXLAB_APP (/srv/sgx-lab/app).
set -eu
R=$1 RUN=$2 ART=$3
LAB=${SGXLAB_SSH:?set SGXLAB_SSH}
APP=${SGXLAB_APP:-/srv/sgx-lab/app}
meta=$(gh api "repos/$R/actions/runs/$RUN" --jq '[.head_sha, (.path | split("/") | last), .head_branch, .event] | @tsv')
sha=$(echo "$meta" | cut -f1) wf=$(echo "$meta" | cut -f2) br=$(echo "$meta" | cut -f3) ev=$(echo "$meta" | cut -f4)
id=$(gh api "repos/$R/actions/runs/$RUN/artifacts?per_page=100" --jq ".artifacts[] | select(.name == \"$ART\" and (.expired | not)) | .id")
[ -n "$id" ] || { echo "run $RUN has no unexpired artifact $ART" >&2; exit 1; }
gh api "repos/$R/actions/artifacts/$id/zip" |
	ssh -o BatchMode=yes "$LAB" "$APP/bin/sgx-lab stage '$R' '$RUN' '$ART' --sha '$sha' --workflow '$wf' --branch '$br' --event '$ev'"
