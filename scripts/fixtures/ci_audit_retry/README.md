# Fixtures for `ci_audit_retry_selftest.sh`

Captured from real runs, not written by hand:

- `npm-fetch-error.txt`: `npm audit signatures` on pablo main, run 47585556777
  (2026-12-06), when the attestations endpoint answered `OK` instead of JSON.
- `pip-audit-finding.txt`: `pip-audit` in pablo run 47567829988 (2026-12-05),
  the first lines of the filelock advisory report.
- `npm-audit-finding.txt`: `npm audit --audit-level=high --omit=dev` against a
  lockfile pinning lodash 4.17.15, run on 2026-12-06.
