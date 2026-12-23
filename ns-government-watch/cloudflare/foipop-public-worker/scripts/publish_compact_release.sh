#!/usr/bin/env bash
# Publish one sealed compact successor release end to end, then read it back live.
#
#   publish_compact_release.sh ARGS_FILE [--from PHASE] [--legacy-smoke-id ID] [--phase-timeout DURATION]
#
# ARGS_FILE holds the compact_publish.py successor arguments on one line (--projection,
# --prior-projection, --successor, --candidate-id, --baseline-config, --state,
# --expect-active-release, --max-records). Every phase runs with --execute under
# `cf run workers-deploy`; upload/verify/activate get R2 temporary credentials scoped to the
# release prefix (with_r2_temp.py). The first failure stops the run. Phases are resumable:
# pass --from to restart at a phase (--from readback only reads the live site). Logs, readback and a summary go beside the --state dir.
# Each phase is killed after --phase-timeout (a `timeout` DURATION such as 90m; default
# $PHASE_TIMEOUT or 90m) and the run stops naming that phase; rerun with --from it.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); worker=$(dirname "$here")
args_file=${1:?args file}; shift
from=plan; smoke_id=fpgz-gs7p; phase_timeout=${PHASE_TIMEOUT:-90m}
while [ $# -gt 0 ]; do case $1 in
  --from) from=$2; shift 2;; --legacy-smoke-id) smoke_id=$2; shift 2;;
  --phase-timeout) phase_timeout=$2; shift 2;;
  *) echo "unknown option $1" >&2; exit 2;; esac; done
repo=$(cd "$worker/../../.." && pwd)
PY=${PY:-$repo/.venv/bin/python}
command -v "$PY" >/dev/null || { echo "python not found: $PY (set PY)" >&2; exit 2; }
journal_root=$("$PY" -c 'import sys; sys.path.insert(0, sys.argv[1]); import foipop_runtime_paths as p; print(p.compact_publish_journal_root())' "$repo/ns-government-watch/scripts")
# Every phase re-verifies the sealed projection, which re-renders dataset pages with the
# trusted renderer of THIS checkout. Without its build each phase fails with a traceback.
renderer=$(cd "$worker/../.." && pwd)/record-artifacts/dist/cli.js
[ -f "$renderer" ] || { echo "renderer build missing: $renderer" >&2
  echo "build it first: (cd $(dirname "$(dirname "$renderer")") && npm ci && npm run build)" >&2; exit 2; }
read -r -a C < "$args_file"
arg() { local i; for ((i=0; i<${#C[@]}; i++)); do [ "${C[i]}" = "$1" ] && { echo "${C[i+1]}"; return; }; done; echo "missing $1 in $args_file" >&2; exit 2; }
projection=$(arg --projection); baseline=$(arg --baseline-config); state=$(arg --state)
release=$("$PY" -c 'import json,sys; print(json.load(open(sys.argv[1]+"/release-manifest.json"))["release_id"])' "$projection")
read -r bucket origin < <("$PY" -c 'import json,sys; d=json.load(open(sys.argv[1]))
print(next(b["bucket_name"] for b in d["r2_buckets"] if b["binding"]=="PUBLIC_OBJECTS"), d["vars"]["PUBLIC_BASE_URL"].rstrip("/"))' "$baseline")
out=$(dirname "$state")/publish-$release; mkdir -p "$out"
echo "release=$release bucket=$bucket origin=$origin logs=$out"

phase() {  # phase NAME [extra args]
  local name=$1; shift; local r2=()
  case $name in upload|verify|activate) r2=("$PY" "$here/with_r2_temp.py" "$bucket" "releases/$release/");; esac
  local rc=0 started=$SECONDS
  # timeout signals its whole process group (cf, with_r2_temp, python) and escalates to KILL.
  (cd "$worker" && timeout --kill-after=60 "$phase_timeout" cf run workers-deploy -- "${r2[@]}" "$PY" scripts/compact_publish.py "$name" "${C[@]}" --execute "$@") \
      > "$out/$name.out" 2>&1 || rc=$?
  if [ $rc = 0 ]; then echo "$name=0 ($((SECONDS-started))s)"; return 0; fi
  if [ $rc = 124 ] || [ $rc = 137 ]; then
    echo "$name TIMED OUT after $phase_timeout (exit $rc); resume with --from $name. Tail of $out/$name.out:"
  else echo "$name FAILED (exit $rc); tail of $out/$name.out:"; fi
  grep -vE '^\s+"|^\s*[][{}],?$' "$out/$name.out" | tail -15; return 1
}

phases=(plan schema-check upload import verify lease deploy activate smoke)
started=0
for p in "${phases[@]}"; do
  [ "$p" = "$from" ] && started=1; [ $started = 1 ] || continue
  if [ "$p" = schema-check ]; then
    if ! phase schema-check; then
      # The first layout release needs the additive layout tables; schema-check names them.
      grep -q "run the schema-extend phase" "$out/schema-check.out" || exit 1
      phase schema-extend && phase schema-check || exit 1
    fi
    continue  # schema-check runs once when it passes first time
  fi
  if [ "$p" = smoke ]; then phase smoke --legacy-smoke-id "$smoke_id" || exit 1; continue; fi
  phase "$p" || exit 1
done
[ $started = 1 ] || [ "$from" = readback ] || { echo "unknown --from phase $from" >&2; exit 2; }

# Live readback: health, every member's record page, every dataset link those pages carry.
rb=$out/readback; mkdir -p "$rb"
cf curl "$origin/health" -s > "$rb/health.json"
"$PY" -c 'import json,sys; h=json.load(open(sys.argv[1])); assert h["ok"] and h["compact_preview"]["release_id"]==sys.argv[2], h' "$rb/health.json" "$release"
"$PY" -c 'import json,sys; print("\n".join(r["record_id"] for r in json.load(open(sys.argv[1]+"/release-manifest.json"))["records"]))' "$projection" > "$rb/ids.txt"
fail=0
while read -r id; do
  code=$(cf curl "$origin/records/$id" -s -o "$rb/$id.html" -w '%{http_code}')
  [ "$code" = 200 ] || { echo "record $id $code"; fail=$((fail+1)); }
done < "$rb/ids.txt"
{ grep -ohE 'href="/records/[a-z0-9-]+/datasets/[^"]+"' "$rb"/*.html || true; } | sed 's/^href="//;s/"$//' | sort -u > "$rb/dataset-hrefs.txt"
while read -r route; do
  code=$(cf curl "$origin$route" -s -o /dev/null -w '%{http_code}')
  [ "$code" = 200 ] || { echo "dataset $route $code"; fail=$((fail+1)); }
done < "$rb/dataset-hrefs.txt"
styled=$(grep -l 'style="' "$rb"/*.html | wc -l || true)
rows=$("$PY" -c 'import glob,json,os,sys
fs=glob.glob(sys.argv[2]+"/*/*/**/progress.json",recursive=True)
print(sum(json.load(open(f))["rows_written"] for f in fs if f.split("/")[-2]==sys.argv[1]))' "$release" "$journal_root")
summary="release=$release records=$(wc -l < "$rb/ids.txt") dataset_links=$(wc -l < "$rb/dataset-hrefs.txt") failures=$fail styled_pages=$styled rows_written=$rows"
echo "$summary" | tee "$out/summary.txt"
[ "$fail" = 0 ] && [ "$styled" = 0 ]
