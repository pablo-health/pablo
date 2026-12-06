#!/usr/bin/env bash
# Selftest for ci_audit_retry.sh: a network failure gets one retry, a finding
# or any other failure gets none. Each case's log is printed, so the run log
# shows the retry. Fixtures are captured output (fixtures/ci_audit_retry/).
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
fx=$here/fixtures/ci_audit_retry
tmp=$(mktemp -d)
trap 'rm -rf "${tmp:?}"' EXIT

# The fake audit prints the fixture on line <call> of its plan and exits with
# that line's code; "-" prints nothing.
cat >"$tmp/fake-audit" <<'FAKE'
#!/usr/bin/env bash
n=$(($(cat "$FAKE_DIR/calls") + 1))
echo "$n" >"$FAKE_DIR/calls"
read -r file rc < <(sed -n "${n}p" "$FAKE_DIR/plan")
[[ $file == - ]] || cat "$file"
exit "$rc"
FAKE
chmod +x "$tmp/fake-audit"
cat "$fx/npm-fetch-error.txt" "$fx/pip-audit-finding.txt" >"$tmp/both.txt"
export FAKE_DIR=$tmp CI_AUDIT_RETRY_DELAY=0

failed=0
# check <name> <want exit> <want runs> <plan line>...
check() {
  local name=$1 want_rc=$2 want_runs=$3 rc=0 runs
  shift 3
  printf '%s\n' "$@" >"$tmp/plan"
  echo 0 >"$tmp/calls"
  "$here/ci_audit_retry.sh" "$tmp/fake-audit" >"$tmp/log" 2>&1 || rc=$?
  runs=$(cat "$tmp/calls")
  if [[ $rc == "$want_rc" && $runs == "$want_runs" ]]; then
    echo "ok   $name: exit $rc, $runs run(s)"
  else
    echo "FAIL $name: exit $rc, $runs run(s); want exit $want_rc, $want_runs run(s)"
    failed=1
  fi
  sed 's/^/     | /' "$tmp/log"
}

check "a clean audit runs once" 0 1 "- 0"
check "registry error, then clean: retried once" 0 2 "$fx/npm-fetch-error.txt 1" "- 0"
check "registry error twice: fails after one retry" 1 2 \
  "$fx/npm-fetch-error.txt 1" "$fx/npm-fetch-error.txt 1" "- 0"
check "pip-audit finding: no retry" 1 1 "$fx/pip-audit-finding.txt 1" "- 0"
check "npm audit finding: no retry" 1 1 "$fx/npm-audit-finding.txt 1" "- 0"
check "finding beside a registry error: no retry" 1 1 "$tmp/both.txt 1" "- 0"
check "other failure: no retry, exit code kept" 3 1 "- 3" "- 0"

exit "$failed"
