#!/usr/bin/env bash
# Run a dependency audit, and run it once more if it failed on the network.
#
# pip-audit and npm audit exit non-zero both for a finding and for a registry
# that did not answer. The output tells them apart: a finding fails at once,
# a fetch error, timeout or 5xx with no finding in it gets one more try, and
# any other failure fails at once.
#
# Usage: scripts/ci_audit_retry.sh <command> [args...]
# CI_AUDIT_RETRY_DELAY: seconds to wait before the retry (default 30).
set -uo pipefail

finding_re='Found [0-9]+ known vulnerabilit|[0-9]+ (low|moderate|high|critical) severity vulnerabilit|[0-9]+ vulnerabilities \(|invalid (registry )?signature|missing registry signature|invalid attestation'
network_re='FETCH_ERROR|ETIMEDOUT|ECONNRESET|ECONNREFUSED|EAI_AGAIN|ENOTFOUND|socket hang up|audit endpoint returned an error|invalid json response body|ConnectionError|ConnectTimeout|ReadTimeout|Read timed out|Max retries exceeded|Temporary failure in name resolution|code E5[0-9][0-9]|5[0-9][0-9] Server Error|Service Unavailable|Bad Gateway|Gateway Time-?out'

(($#)) || { echo "usage: $0 <command> [args...]" >&2; exit 2; }
out=$(mktemp)
trap 'rm -f "${out:?}"' EXIT

run() {
  "$@" 2>&1 | tee "$out"
  return "${PIPESTATUS[0]}"
}

run "$@" && exit 0
rc=$?
if grep -qE "$finding_re" "$out" || ! grep -qE "$network_re" "$out"; then
  exit "$rc"
fi
delay=${CI_AUDIT_RETRY_DELAY:-30}
echo "::warning::$1 failed on the network (exit $rc); retrying once in ${delay}s"
sleep "$delay"
run "$@"
