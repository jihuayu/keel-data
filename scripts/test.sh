#!/usr/bin/env bash
set -euo pipefail

compiler=${KEELC:-keelc}
if ! keelc_bin=$(command -v -- "$compiler") || [[ ! -x "$keelc_bin" ]]; then
    printf 'Cannot find executable Keel compiler %s\n' "$compiler" >&2
    exit 1
fi
case "$keelc_bin" in
    /*) ;;
    *) keelc_bin="$PWD/$keelc_bin" ;;
esac

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
scratch=$(mktemp -d "$repo/.keel-test.XXXXXX")
trap 'rm -rf -- "$scratch"' EXIT

# Keel places native objects next to the project manifest. Give this run a
# fresh copy of the sources so it starts cold and can clean up its own cache.
mkdir "$scratch/project" "$scratch/tmp"
(
    cd -- "$repo"
    tar -c --exclude=.keel-cache -f - keel.mod x tests/fixtures tests/obs_sketches
) | tar -x -f - -C "$scratch/project"
cd -- "$scratch/project"
export TMPDIR="$scratch/tmp"
export KEEL_CACHE_DIR="$scratch/cache"
export KEEL_LOCAL_CACHE_DIR="$scratch/local-cache"
export KEEL_GLOBAL_CACHE_DIR="$scratch/global-cache"

printf 'Building x/sql with build.keel\n'
"$keelc_bin" build x/sql -o "$scratch/libsql.a"
printf 'PASS x/sql native build\n'

printf 'Building x/sqlite with build.keel\n'
"$keelc_bin" build x/sqlite -o "$scratch/libsqlite.a"
printf 'PASS x/sqlite native build\n'

printf '\nRunning obs sketch tests\n'
for sketch_test in latency_histogram_test hyperloglog_test integration_test; do
    printf '\nRunning %s (normal)\n' "$sketch_test"
    "$keelc_bin" test "tests/obs_sketches/$sketch_test.keel"
    printf 'PASS %s (normal)\n' "$sketch_test"

    printf '\nRunning %s (--sanitize=mem)\n' "$sketch_test"
    "$keelc_bin" test "tests/obs_sketches/$sketch_test.keel" --sanitize=mem
    printf 'PASS %s (--sanitize=mem)\n' "$sketch_test"
done

run_fixture() {
    local name=$1
    printf '\nRunning %s\n' "$name"
    "$keelc_bin" run "tests/fixtures/$name.keel"
    printf 'PASS %s\n' "$name"
}

run_fixture x_sqlite_demo
run_fixture x_sqlite_prod_demo
run_fixture x_sql_pool_demo
run_fixture x_sql_hook_demo
run_fixture x_obs_demo
run_fixture x_sql_types_demo
run_fixture x_migrate_demo
run_fixture x_driver_pools_demo
run_fixture std_data_demo
run_fixture x_pg_prod_demo
run_fixture x_mysql_prod_demo
run_fixture x_mysql_demo
run_fixture std_pg_demo
run_fixture std_redis_demo
run_fixture x_kafka_demo
run_fixture x_kafka_prod_demo
run_fixture x_redis_prod_demo
run_fixture x_mysql_protocol_demo
run_fixture x_s3_demo
run_fixture x_nats_amqp_demo

assert_no_matches() {
    local pattern=$1 status=0
    grep -rnF -- "$pattern" x/ || status=$?
    if [[ $status -ne 1 ]]; then
        printf '\nFAIL scanning x/ for %s (grep exit %s)\n' "$pattern" "$status" >&2
        return 1
    fi
    printf 'PASS x/ has 0 matches for %s\n' "$pattern"
}

printf '\n'
assert_no_matches 'std.internal'
assert_no_matches 'keel/runtime/'
printf '\nPASS 2 native builds, 3 sketch test files in both modes, 20 fixtures, and 2 source scans\n'
