# Pablo practice export (captured)

`practice.zip` is a real practice export, not a hand-written one. It was
captured by running the practice export (the code behind
`POST /api/admin/tenant-export`) over a synthetic practice on Postgres:

```
PABLO_EXPORT_CAPTURE=/tmp/practice.zip \
  pytest backend/tests_integration/api/test_pablo_export_round_trip.py
```

The practice is seeded by `tests_integration/database/pablo_export_practice.py`
and every name and detail in it is invented: two clinicians, three clients,
signed notes by each clinician, past, upcoming and cancelled appointments,
an uploaded PDF, a submitted intake form, a confirmed diagnosis and a charge.

Re-capture it when the export format changes, and update the ids the reader
tests name.
