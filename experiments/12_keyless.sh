#!/usr/bin/env bash
# Experiment 12 on the macOS host: starts and removes its own container. Usage: bash 12_keyless.sh smoke|full|big  (run from experiments/; big = only the five 10^7 cases)
# Environment: IMAGE, MIN_MB (free MB in the container below which it aborts, 8000; 15000 in mode big), BIG=0 (no 10^7 group), WROWS (rows of the wide case)
set -euo pipefail
exec 2>&1
MODE=${1:-}
case "$MODE" in smoke|full|big) ;; *) echo "usage: bash 12_keyless.sh smoke|full|big"; exit 2 ;; esac
if [ "$MODE" = big ]; then MIN_MB=${MIN_MB:-15000}; fi
C=rowvioli-exp12
FAILS=0

cleanup() { docker rm -f -v "$C" >/dev/null 2>&1 || true; }
trap cleanup EXIT
trap 'exit 130' INT TERM

dx() { docker exec "$C" "$@"; }
host_free_gb() { df -g /System/Volumes/Data | awk 'NR==2{print $4}'; }
cont_free_mb() {
  local p=/var/lib/postgresql/data
  docker exec "$C" test -d "$p" || p=/var/lib/postgresql  # 18+ images keep the data below the volume root
  docker exec "$C" df -Pm "$p" | awk 'NR==2{print $4}'
}
report_free() { echo "FREE $1: host_gb=$(host_free_gb) container_mb=$(cont_free_mb || true)"; }
guard() {
  local h c
  h=$(host_free_gb || true); c=$(cont_free_mb || true)
  if [ "${h:-0}" -lt 40 ] || [ "${c:-0}" -lt "${MIN_MB:-8000}" ]; then
    echo "ABORT: disk host_free_gb=${h:-?} container_free_mb=${c:-?}"
    exit 3
  fi
}

start_container() { # image; returns 1 when it cannot be pulled or started
  local i
  cleanup
  docker run -d --name "$C" --cpus 2 --memory 4g --shm-size 1g -e POSTGRES_PASSWORD=x -v "$PWD":/exp:ro "$1" \
    -c work_mem=256MB -c autovacuum_naptime=15s >/dev/null || return 1
  for i in $(seq 1 60); do
    # -h 127.0.0.1: the temporary server of the image's init listens on the socket only
    if docker exec "$C" pg_isready -h 127.0.0.1 -U postgres -q; then return 0; fi
    sleep 1
  done
  return 1
}

fail() { echo "CASE FAILED: $*"; FAILS=$((FAILS+1)); }

kcase() { # n pct dup replace verify shape [PGOPTIONS]
  guard
  echo "=== CASE n=$1 pct=$2 dup=$3 replace=$4 verify=$5 shape=$6 PGOPTIONS=${7:-} tidscan=${TIDSCAN:-0}"
  dx dropdb -U postgres --if-exists -f k
  dx createdb -U postgres k
  docker exec -e "PGOPTIONS=${7:-}" "$C" psql -U postgres -d k -q -v ON_ERROR_STOP=1 \
    -v n="$1" -v pct="$2" -v dup="$3" -v replace="$4" -v verify="$5" -v shape="$6" ${TIDSCAN:+-v tidscan=1} -f /exp/12_keyless.sql \
    || fail "kcase $*"
  dx dropdb -U postgres --if-exists -f k
}

scase() { # file [psql args]  (the wide and the rename case)
  guard
  echo "=== CASE $*"
  dx dropdb -U postgres --if-exists -f k
  dx createdb -U postgres k
  docker exec "$C" psql -U postgres -d k -q -v ON_ERROR_STOP=1 "${@:2}" -f "/exp/$1" || fail "scase $*"
  dx dropdb -U postgres --if-exists -f k
}

sq() { docker exec "$C" psql -U postgres -d s -q -v ON_ERROR_STOP=1 "$@" </dev/null; }
sqi() { docker exec -i "$C" psql -U postgres -d s -q -v ON_ERROR_STOP=1 "$@"; }

series() { # variant n rounds_free rounds_held pause_s wait_s
  local v=$1 n=$2 r1=$3 r2=$4 p=$5 w=$6 r held=0 pid
  echo "=== SERIES $v n=$n"
  dx dropdb -U postgres --if-exists -f s
  dx createdb -U postgres s
  sq -v n="$n" -v dup=0 -f /exp/12_keyless_mirror.sql
  sq -c "CREATE UNLOGGED TABLE stage AS SELECT * FROM m; ANALYZE stage"
  series_print() {
    sq -At -c "SELECT format('SERIES variant=$v round=$r held=$held size=%s dead=%s last_autovacuum=%s', pg_relation_size('m'), s.n_dead_tup, s.last_autovacuum) FROM pg_stat_user_tables s WHERE s.relname = 'm'"
  }
  series_round() {
    if [ "$v" = replace ]; then
      sqi <<EOS
\timing on
BEGIN;
DELETE FROM ONLY m;
INSERT INTO m SELECT * FROM stage;
COMMIT;
EOS
    else
      sqi -v shape=min -v stg=stage -v round="$r" <<EOS
UPDATE stage SET comment = 'r' || (:round)::text WHERE id % 100 = :round % 100;
ANALYZE stage;
\ir /exp/12_keyless_diff.sql
\ir /exp/12_keyless_publish.sql
EOS
    fi
    sleep "$p"
    series_print
  }
  r=0
  while [ "$r" -lt "$r1" ]; do r=$((r+1)); guard; series_round; done
  docker exec -e PGAPPNAME=exp12hold "$C" psql -U postgres -d s -q \
    -c "BEGIN ISOLATION LEVEL REPEATABLE READ; SELECT count(*) FROM pg_class; SELECT pg_sleep(600);" >/dev/null </dev/null &
  pid=$!
  sleep 3
  echo "HOLD sessions=$(sq -At -c "SELECT count(*) FROM pg_stat_activity WHERE application_name = 'exp12hold'")"
  held=1
  while [ "$r" -lt $((r1+r2)) ]; do r=$((r+1)); guard; series_round; done
  sq -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE application_name = 'exp12hold'" >/dev/null
  wait "$pid" || true
  held=0
  sleep "$w"
  r=after_release
  series_print
  dx dropdb -U postgres --if-exists -f s
}

bigcases() { # n: the four cases that show the load on the database; shape min is ruled out (measurements, section 18)
  bc 1 kcase "$1" 1 0 1 0 array
  bc 2 kcase "$1" 0 0 0 0 array
  bc 3 kcase "$1" 100 0 0 0 array
  bc 4 kcase "$1" 1 0 0 0 array "-c work_mem=4MB"
  # the delete by ctid as a TID scan per row: left alone, the planner hashes the whole mirror
  TIDSCAN=1 bc 5 kcase "$1" 1 0 0 0 array "-c statement_timeout=300s"
}
bc() { # number command...: BIGONLY=<number> runs that case alone
  if [ -n "${BIGONLY:-}" ] && [ "$BIGONLY" != "$1" ]; then return 0; fi
  shift; "$@"
}

if [ "$MODE" = big ]; then
  N2=10000000
elif [ "$MODE" = smoke ]; then
  N1=10000; N2=10000; WROWS=2000; R1=2; R2=2; PAUSE=2; WAIT=2
else
  N1=1000000; N2=10000000; WROWS=${WROWS:-100000}; R1=8; R2=5; PAUSE=30; WAIT=60
fi

echo "=== experiment 12 $MODE, image ${IMAGE:-postgres:16-alpine}, $(date)"
start_container "${IMAGE:-postgres:16-alpine}" || { echo "cannot start the container"; exit 1; }
report_free start

if [ "$MODE" = big ]; then
  bigcases "$N2"
else
kcase "$N1" 0 0 1 1 min
kcase "$N1" 1 0 0 1 min
kcase "$N1" 1 0 0 1 array
kcase "$N1" 10 0 0 1 min
kcase "$N1" 100 0 0 1 min
kcase "$N1" 1 10 0 1 array
# the second pass joins every changed duplicate back to the mirror without a hash: bounded, a timeout is a result
kcase "$N1" 1 10 0 1 min "-c statement_timeout=120s"
kcase "$N1" 1 0 0 0 min "-c work_mem=4MB"
scase 12_keyless_wide.sql -v rows="$WROWS"
scase 12_keyless_rename.sql
series replace "$N1" "$R1" "$R2" "$PAUSE" "$WAIT"
series bag "$N1" "$R1" "$R2" "$PAUSE" "$WAIT"
if [ "${BIG:-1}" = 1 ]; then  # BIG=0 leaves out the 10^7 group, which needs about 15 GB free in Docker's disk
  kcase "$N2" 1 0 1 0 array
  kcase "$N2" 0 0 0 0 array
  kcase "$N2" 100 0 0 0 array
fi

if [ "$MODE" = full ]; then
  for img in postgres:15-alpine postgres:19-alpine; do
    echo "=== VERSION $img"
    if start_container "$img"; then
      kcase "$N1" 1 0 0 1 min
    else
      echo "SKIP: $img"
    fi
  done
fi
if [ "$MODE" = smoke ]; then bigcases "$N2"; fi
fi # mode is not big

report_free end
echo "=== done, failed cases: $FAILS"
[ "$FAILS" -eq 0 ] || exit 1
