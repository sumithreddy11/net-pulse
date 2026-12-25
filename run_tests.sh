#!/usr/bin/env bash
# Runs all tests. The controller tests need Ryu and are skipped if it is not found.
#   ./run_tests.sh            everything
#   ./run_tests.sh zones      only test modules with "zones" in their name
set -u
cd "$(dirname "$0")"
export PYTHONDONTWRITEBYTECODE=1
jobs=2
logs=$(mktemp -d)
trap 'rm -rf "$logs"' EXIT

run_module() {
    local python=$1 file=$2 log=$3/$(basename "$2" .py)
    local module=${file%.py}
    if "$python" -m unittest "${module//\//.}" >"$log" 2>&1; then
        printf 'ok    %-45s %s\n' "$file" "$(grep '^Ran' "$log")"
    else
        printf 'FAIL  %s\n' "$file"
        cat "$log"
        return 1
    fi
}
export -f run_module

run_folder() {
    ls "$2"/test_*"${filter}"*.py 2>/dev/null |
        xargs -r -P "$jobs" -I{} bash -c 'run_module "$@"' _ "$1" {} "$logs"
}

filter=${1:-}
result=0
run_folder python3 tests/unit || result=1

ryu=${RYU_MANAGER:-$(command -v ryu-manager || echo "$HOME/ryu-env/bin/ryu-manager")}
if [ -x "$ryu" ]; then
    run_folder "$(dirname "$ryu")/python" tests/controller || result=1
else
    echo "skip  tests/controller (ryu-manager not found; set RYU_MANAGER)"
fi
[ "$result" = 0 ] && echo "All tests passed" || echo "Some tests failed"
exit "$result"
