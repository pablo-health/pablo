# Patient export format

A patient export is one client's chart in a form a person can read and a
script, an agent or another system can load without running Pablo. It meets a
client's right of access (45 CFR 164.524) and lets a chart move wherever it
needs to go next.

## Requesting an export

```
GET /api/patients/{patient_id}/export
```

| Parameter | Values | Default |
| --- | --- | --- |
| `format` | `zip`, `pdf` or `json` | `json` |
| `include_transcripts` | `true` or `false` | `false` |
| `include_psychotherapy_notes` | `true` or `false` | `false` |

`zip` is the archive described here. `pdf` is the chart document alone.
`json` is an earlier, unversioned shape; build against the archive's
`patient.json` instead.

`include_transcripts` adds each session's transcript. When it is off, a
session has no `transcript` key, so an omitted transcript never reads as an
empty one. `include_psychotherapy_notes` adds the requesting clinician's own
psychotherapy notes, which the right of access does not reach. Both choices
are recorded in `options` and on the export's audit log entry.

## What the archive holds

| File | Contents |
| --- | --- |
| `chart.pdf` | The chart as a document to read or print. |
| `patient.json` | The same chart as structured data. |
| `schema.json` | The JSON Schema that `patient.json` follows. |
| `documents/<id>__<filename>` | Each file uploaded to the chart, as it was uploaded. |
| `intake/<assignment_id>.html` | Each submitted intake form, as a document to read or print. |
| `billing/statement.pdf` | The client's statement: what was charged, paid and owed, by visit. |
| `billing/superbill.pdf` | The receipt for the visits claims were filed for, when every field an insurer needs is on file. |
| `clients.csv` | The client's demographics as one row, for another system's importer. |
| `appointments.csv` | The client's appointments, one row each, for the same. |
| `manifest.json` | Every other file, with its size and SHA-256 checksum. |
| `README.txt` | Which file is which, the schema version, and a pointer to this page. |

`patient.json` lists every file under `documents/` in `documents`, with its
category, uploaded filename, content type, size, SHA-256, upload time, who
uploaded it (`clinician` or `patient`) and its path in the archive.
Psychotherapy-notes documents are included only with
`include_psychotherapy_notes`. A clinician's private working files are not
part of the record and are never included. In `manifest.json`, uploaded
files have kind `document`, intake forms kind `intake_form`, the statement
kind `statement` and the superbill kind `superbill`.

The statement is the one the chart's Balance tab downloads. The superbill is
the one the superbill endpoint renders, over the first to the last date of
service on the client's claims, and it is left out for the same reasons that
endpoint refuses: a visit in that span with no claim, or a provider or line
field an insurer needs that is not on file.

Billing is in a copy made by someone who sees the client's charges and
balance: the client's primary and co-treating clinicians, and whoever bills
for the practice. A copy made by anyone else leaves it out and says so:
`billing_included` is `false` in `patient.json`, where `charges`, `coverage`
and `claims` are then empty lists; the `billing/` folder is absent;
`chart.pdf` and `README.txt` say billing is not in the copy. The `json`
format leaves out the client's rate fields and carries the same
`billing_included`.

## What `patient.json` holds

| Key | Contents |
| --- | --- |
| `patient`, `practitioner` | The client's demographics, and who the record comes from. |
| `sessions` | Each session, with its note and, when asked for, its transcript. |
| `standalone_notes` | Notes written without a session, such as an intake, a treatment plan or a safety plan. |
| `documents` | Each uploaded file, with where it is in the archive and its checksum. |
| `appointments` | The schedule, cancelled appointments included. |
| `outcome_measures` | Each scored instrument, such as a PHQ-9, with its item responses. |
| `message_threads` | Secure messages with the client. An attachment is named by its id in `documents`. |
| `medications` | The medication list. |
| `diagnoses` | Each diagnostic assessment, with the ICD-10-CM code the clinician confirmed. |
| `charges` | The ledger: each charge, payment, adjustment, write-off and credit. |
| `coverage` | Every insurance plan on the chart, the current one marked `active`. |
| `claims` | Each claim filed, with its lines, the payer's adjudication and its timeline. |

`chart.pdf` has a section for each of these. Conversations with the
assistant are not part of the record and are not exported.

How a payment was taken is a category (`card`, `cash`, `check`, `other`).
The card on file is not part of the record: no card brand, last four digits,
expiry or processor identifier is in any export.

Object names follow FHIR where that costs nothing: a session is an
`Encounter`, a note a `DocumentReference`, an instrument result an
`Observation`, a medication a `MedicationStatement`, a diagnosis a
`Condition`, a plan a `Coverage`, a claim a `Claim`. Keys are snake_case
and every timestamp is ISO 8601 with an offset.

## The practice export

```
POST /api/admin/tenant-export
```

| Body field | Values | Default |
| --- | --- | --- |
| `include_transcripts` | `true` or `false` | `false` |
| `include_psychotherapy_notes` | `true` or `false` | `false` |

For an administrator. One ZIP, built one chart at a time and then sent,
holding every chart the caller can open:

| File | Contents |
| --- | --- |
| `patients/<patient_id>/<archive>.zip` | Each client's archive, exactly as the chart's own export builds it. |
| `clients.csv`, `appointments.csv` | The same two files, for every client at once. |
| `audit_log.csv` | The audit rows the caller can read. |
| `manifest.json` | Every other file, with its size and SHA-256 checksum. |

The two options apply to every archive in it. What is in the file is what
the caller's session can read: the charts they hold a grant on, and within
each, what row-level security lets them see. In `manifest.json` each
client's archive has kind `archive`.

`raw: true` keeps the earlier table dump (a tar.gz of four tables, in
`format` `json` or `csv`) for one release, for a caller built against it.

## The schema

The published schema is [export-schema.json](export-schema.json), generated
from the export models. CI fails when the two disagree, so it matches the
`schema.json` an archive ships. Regenerate it with `make export-schema`.

## Versioning

`schema_version` in `patient.json` and `manifest.json` names the version an
archive was written in. The current version is `1.5`.

| Version | Change |
| --- | --- |
| `1.5` | Adds `billing_included`. |
| `1.4` | Adds `clients.csv` and `appointments.csv`, and `service_code` on an appointment. |
| `1.3` | Adds `charges`, `coverage` and `claims`, a Billing section in `chart.pdf`, and the `billing/` folder. |
| `1.2` | Adds `appointments`, `outcome_measures`, `message_threads`, `medications` and `diagnoses`, and a `chart.pdf` section for each. |
| `1.1` | Adds `documents` and the `documents/` and `intake/` folders. |
| `1.0` | The first published version. |

- **Minor** (`1.0` to `1.1`): an additive change, such as a new field or
  file. A consumer written for `1.0` still reads a `1.1` archive.
- **Major** (`1.x` to `2.0`): a rename, a removal or a change of meaning.
  Check the major version before reading anything else.

## The CSV files

`clients.csv` and `appointments.csv` are for another system's importer. Both
are RFC 4180, UTF-8 with a byte-order mark, with a header row always present.
Several codes in one cell are separated by `;`. Column names and their order
are a contract: a later version adds columns and never renames or moves one.

`clients.csv`: `client_id`, `first_name`, `last_name`, `date_of_birth`,
`sex`, `email`, `phone`, `address_line1`, `address_line2`, `city`, `state`,
`postal_code`, `primary_clinician`, `status`, `created_at`,
`diagnosis_codes`. `primary_clinician` is the clinician on the most recent
appointment; `diagnosis_codes` are the confirmed codes from `diagnoses`.

`appointments.csv`: `appointment_id`, `client_id`, `start`, `end`,
`timezone`, `appointment_type`, `status`, `clinician`, `location`,
`note_type`, `cpt_codes`. `location` is the CMS place-of-service code.

## Loading an export into another Pablo install

Settings > Import reads a Pablo export back in: the practice archive, or one
chart's archive. Choose **A Pablo export**, upload the ZIP as it was
downloaded, review the preview, and import.

Before anything is read, every file is checked against `manifest.json`, and
each chart archive inside a practice archive against its own. A missing or
changed file stops the import and names the file. An archive written in a
newer `schema_version` than the install reads is refused; update first.

What comes across:

- each client, with their demographics and status, or added to a client
  already here when the preview matches one or you say it is the same person;
- each note, its content unchanged, filed under your account with who wrote
  it and when it was signed kept beside it; a session's note comes with an
  imported session dated as the original;
- appointments, past and upcoming, with their status, on your calendar;
- each confirmed diagnosis, on the client's problem list;
- each uploaded file, the statement and the superbill, as chart documents.

The preview lists what stays in the export file: submitted intake forms,
the payments ledger, claims, insurance plans, scored questionnaires, secure
messages, medications, transcripts and the audit log. Fees, note templates,
availability, portal accounts and calendar connections are not part of an
export.

Each record is keyed by its id in the install it came from, so importing the
same archive again adds nothing, and an import can be undone from Import
history.
