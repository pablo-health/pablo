// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * A clinician exports a chart from the chart, and the file is the chart.
 *
 * The setup goes through the API: a patient, one visit whose note is
 * finalized with a phrase nobody else would write in its plan, and one
 * session whose transcript carries a second phrase. The export itself is
 * driven the way a clinician does it — the Export action on the chart, the
 * format, the options, the download — and every claim is checked against the
 * bytes the browser saved and the response they came in on, so what is
 * proven is the file a practice would hand over, not the dialog's opinion of
 * it. The archive case also uploads a document through the chart's own
 * Documents tab, and the copy of it in the archive is held to the bytes that
 * were uploaded. A third case has the client fill in the intake form, PHQ-9
 * included, and send a message from the portal, then finds both in the
 * archive the clinician downloads.
 */

import { createHash } from "node:crypto"
import { readFile } from "node:fs/promises"
import type { Download, Page, Response } from "@playwright/test"
import Ajv2020 from "ajv/dist/2020.js"
import JSZip from "jszip"
import { expect, test } from "../fixtures/auth"
import { chartMenuLink } from "../fixtures/chart"
import { parseCsv } from "../fixtures/csv"
import { defaultIntakeVersion, fillTheFormIn } from "../fixtures/intake"
import {
  givePortalContactDetails,
  givePortalInvitation,
  openPortalSection,
  signInToPortal,
} from "../fixtures/portal"
import { giveTranscribedSession, givePatient, giveVisitReadyToBill } from "../fixtures/scenarios"
import { fixtureFile, sha256, toInputFile } from "../fixtures/upload"

// RFC 3339 full-date and date-time, the two JSON Schema formats the export
// schema uses. Shape first, then a real calendar date: 2026-02-30 is shaped
// right and is not a date.
function isFullDate(value: string): boolean {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value)
  if (!m) return false
  const [y, mo, d] = [Number(m[1]), Number(m[2]), Number(m[3])]
  const date = new Date(Date.UTC(y, mo - 1, d))
  return date.getUTCFullYear() === y && date.getUTCMonth() === mo - 1 && date.getUTCDate() === d
}

function isDateTime(value: string): boolean {
  const m = /^(\d{4}-\d{2}-\d{2})[Tt ]([01]\d|2[0-3]):[0-5]\d:([0-5]\d|60)(\.\d+)?([Zz]|[+-]([01]\d|2[0-3]):[0-5]\d)$/.exec(value)
  return m !== null && isFullDate(m[1])
}

/**
 * A validator for an export's own schema.json. Ajv checks a format only once
 * it is registered, and in strict mode it refuses a schema naming one it
 * doesn't know, so a format the schema adds later fails here instead of
 * passing unchecked.
 */
function exportValidator(schema: object) {
  const ajv = new Ajv2020({ allErrors: true })
  ajv.addFormat("date", { validate: isFullDate })
  ajv.addFormat("date-time", { validate: isDateTime })
  return ajv.compile(schema)
}

interface ExportedSession {
  id: string
  transcript?: { format: string; content: string }
  finalized_at: string | null
}

interface ExportedChart {
  patient: { id: string }
  sessions: ExportedSession[]
  options: { include_transcripts: boolean; include_psychotherapy_notes: boolean }
}

interface SavedExport {
  response: Response
  download: Download
  bytes: Buffer
}

const VISIT = {
  service_code: "90834",
  place_of_service: "11" as const,
  diagnosis_codes: ["F41.1"],
}

/**
 * Open the dialog from the chart, make the choices, and keep what the browser
 * saved together with the response it came from.
 */
async function exportFromChart(
  page: Page,
  format: "Archive" | "JSON" | "PDF",
  options: { transcripts?: boolean } = {},
): Promise<SavedExport> {
  await page.getByRole("button", { name: "Export", exact: true }).click()
  const dialog = page.getByRole("dialog", { name: "Export this chart" })
  await expect(dialog).toBeVisible()

  await expect(
    dialog.getByRole("button", { name: /^Archive/ }),
    "the archive is the default choice",
  ).toHaveAttribute("aria-pressed", "true")
  await dialog.getByRole("button", { name: new RegExp(`^${format}`) }).click()
  const transcripts = dialog.getByRole("checkbox", { name: "Include session transcripts" })
  await expect(transcripts).not.toBeChecked()
  await expect(
    dialog.getByRole("checkbox", { name: "Include psychotherapy notes" }),
  ).not.toBeChecked()
  if (options.transcripts) await transcripts.check()

  await dialog.getByRole("button", { name: "Continue" }).click()
  await expect(dialog).not.toContainText(/HIPAA|CFR|164\./)

  const served = page.waitForResponse(
    (response) =>
      /\/api\/patients\/[^/]+\/export\?/.test(response.url()) &&
      response.request().method() === "GET",
  )
  const saved = page.waitForEvent("download")
  await dialog.getByRole("button", { name: "Download" }).click()
  const [response, download] = await Promise.all([served, saved])
  expect(response.status(), `the export is served (${response.status()})`).toBe(200)

  const path = await download.path()
  const bytes = await readFile(path)
  await expect(dialog.getByText("Your download has started.")).toBeVisible()
  await dialog.getByRole("button", { name: "Close", exact: true }).click()
  await expect(dialog).toBeHidden()
  return { response, download, bytes }
}

const ARCHIVE_FILES = [
  "README.txt",
  "appointments.csv",
  "billing/statement.pdf",
  "chart.pdf",
  "clients.csv",
  "manifest.json",
  "patient.json",
  "schema.json",
]

interface ExportedDocument {
  id: string
  category: string
  filename: string
  content_type: string
  bytes: number
  sha256: string
  uploaded_by: string
  archive_path: string
}

interface ArchiveManifest {
  schema_version: string
  options: ExportedChart["options"]
  files: { path: string; bytes: number; sha256: string; kind: string }[]
}

/** Every file in the ZIP, by name. */
async function unzip(bytes: Buffer): Promise<Map<string, Buffer>> {
  const archive = await JSZip.loadAsync(bytes)
  const files = new Map<string, Buffer>()
  for (const [name, entry] of Object.entries(archive.files)) {
    if (!entry.dir) files.set(name, await entry.async("nodebuffer"))
  }
  return files
}

/** The name in a Content-Disposition header, if the response sent one. */
function dispositionFilename(response: Response): string | null {
  const header = response.headers()["content-disposition"]
  return header?.match(/filename="([^"]+)"/)?.[1] ?? null
}

test.describe("patient export", () => {
  test("the chart's Export action downloads the chart as JSON and as PDF", async ({
    api,
    signedInPage: page,
  }) => {
    const marker = Date.now().toString(36)
    const planSentinel = `Revisit the lighthouse plan ${marker}`
    const transcriptSentinel = `The ferry was late again ${marker}`

    const patient = await givePatient(api)
    const visit = await giveVisitReadyToBill(api, patient.id, VISIT, planSentinel)
    const transcribed = await giveTranscribedSession(
      api,
      patient.id,
      `Clinician: How was the week?\nClient: ${transcriptSentinel}.`,
    )

    await page.goto(`/dashboard/patients/${patient.id}`)
    await expect(
      page.getByRole("heading", { name: `${patient.first_name} ${patient.last_name}` }),
    ).toBeVisible()

    // --- JSON, as the defaults leave it ------------------------------------
    const json = await exportFromChart(page, "JSON")
    expect(json.response.url()).toContain("format=json")
    expect(json.response.url()).toContain("include_transcripts=false")
    expect(json.response.url()).toContain("include_psychotherapy_notes=false")
    expect(json.response.headers()["content-type"]).toContain("application/json")

    const served = dispositionFilename(json.response)
    if (served) {
      expect(json.download.suggestedFilename()).toBe(served)
    } else {
      expect(json.download.suggestedFilename()).toMatch(
        new RegExp(`^patient_${patient.id}_export_\\d{4}-\\d{2}-\\d{2}\\.json$`),
      )
    }

    const text = json.bytes.toString("utf8")
    const chart = JSON.parse(text) as ExportedChart
    expect(chart.patient.id).toBe(patient.id)
    expect(chart.options).toEqual({
      include_transcripts: false,
      include_psychotherapy_notes: false,
    })
    expect(text).toContain(planSentinel)
    const noted = chart.sessions.find((session) => session.id === visit.sessionId)
    expect(noted?.finalized_at, "the seeded note is exported finalized").toBeTruthy()
    expect(chart.sessions.map((session) => session.id)).toContain(transcribed.id)
    for (const session of chart.sessions) {
      expect(session, "no transcript key by default").not.toHaveProperty("transcript")
    }
    expect(text).not.toContain(transcriptSentinel)

    // --- PDF ----------------------------------------------------------------
    const pdf = await exportFromChart(page, "PDF")
    expect(pdf.response.url()).toContain("format=pdf")
    expect(pdf.response.headers()["content-type"]).toContain("application/pdf")
    const pdfName = dispositionFilename(pdf.response)
    expect(pdfName, "the PDF names itself").toBeTruthy()
    expect(pdf.download.suggestedFilename()).toBe(pdfName)
    expect(pdf.bytes.subarray(0, 4).toString("latin1")).toBe("%PDF")
    expect(pdf.bytes.length, "a PDF with a chart in it, not an empty shell").toBeGreaterThan(1500)

    // --- JSON with transcripts ---------------------------------------------
    const withTranscripts = await exportFromChart(page, "JSON", { transcripts: true })
    expect(withTranscripts.response.url()).toContain("include_transcripts=true")
    const fuller = JSON.parse(withTranscripts.bytes.toString("utf8")) as ExportedChart
    expect(fuller.options.include_transcripts).toBe(true)
    const heard = fuller.sessions.find((session) => session.id === transcribed.id)
    expect(heard?.transcript?.content).toContain(transcriptSentinel)
    expect(withTranscripts.bytes.toString("utf8")).toContain(planSentinel)
  })

  test("the default export is an archive whose data validates against the schema it ships", async ({
    api,
    signedInPage: page,
  }) => {
    const marker = Date.now().toString(36)
    const planSentinel = `Walk the harbor path ${marker}`
    const transcriptSentinel = `The gulls were loud today ${marker}`

    const patient = await givePatient(api)
    const visit = await giveVisitReadyToBill(api, patient.id, VISIT, planSentinel)
    await giveTranscribedSession(
      api,
      patient.id,
      `Clinician: What stood out?\nClient: ${transcriptSentinel}.`,
    )

    await page.goto(`/dashboard/patients/${patient.id}`)
    await expect(
      page.getByRole("heading", { name: `${patient.first_name} ${patient.last_name}` }),
    ).toBeVisible()

    // A document filed on the chart the way a clinician files one.
    const records = fixtureFile("records.pdf", "application/pdf")
    await chartMenuLink(page, /Documents/).click()
    await page.getByTestId("patient-document-file-input").setInputFiles(toInputFile(records))
    await expect(
      page.getByRole("listitem").filter({ hasText: records.name }),
      "the upload lands on the chart",
    ).toBeVisible()

    const zip = await exportFromChart(page, "Archive")
    expect(zip.response.url()).toContain("format=zip")
    expect(zip.response.headers()["content-type"]).toContain("application/zip")
    const zipName = dispositionFilename(zip.response)
    expect(zipName).toMatch(new RegExp(`^patient_${patient.id}_export_\\d{4}-\\d{2}-\\d{2}\\.zip$`))
    expect(zip.download.suggestedFilename()).toBe(zipName)

    const files = await unzip(zip.bytes)
    const read = (name: string): Buffer => {
      const data = files.get(name)
      if (!data) throw new Error(`${name} is missing from the archive`)
      return data
    }

    // patient.json against the schema.json shipped beside it.
    const schema = JSON.parse(read("schema.json").toString("utf8")) as object
    const validate = exportValidator(schema)
    const text = read("patient.json").toString("utf8")
    const document = JSON.parse(text) as {
      schema_version: string
      billing_included: boolean
      options: ExportedChart["options"]
      patient: { identifier: string }
      sessions: {
        id: string
        transcript?: unknown
        document_reference: { finalized_at: string | null } | null
      }[]
      documents: ExportedDocument[]
    }
    expect(validate(document), JSON.stringify(validate.errors)).toBe(true)

    // The uploaded document is in the archive as the bytes that were sent.
    expect(document.documents).toHaveLength(1)
    const [uploaded] = document.documents
    expect(uploaded).toMatchObject({
      category: "chart",
      filename: records.name,
      content_type: "application/pdf",
      bytes: records.body.length,
      sha256: sha256(records.body),
      uploaded_by: "clinician",
      archive_path: `documents/${uploaded.id}__${records.name}`,
    })
    expect(sha256(read(uploaded.archive_path)), "the extracted file is the uploaded file").toBe(
      sha256(records.body),
    )
    expect([...files.keys()].sort()).toEqual([...ARCHIVE_FILES, uploaded.archive_path].sort())
    expect(document.schema_version).toBe("1.5")
    // The client's own clinician exports: the billing record is in the copy.
    expect(document.billing_included).toBe(true)
    expect(document.options).toEqual({
      include_transcripts: false,
      include_psychotherapy_notes: false,
    })
    expect(document.patient.identifier).toBe(patient.id)
    const noted = document.sessions.find((session) => session.id === visit.sessionId)
    expect(noted?.document_reference?.finalized_at, "the seeded note is exported finalized").toBeTruthy()
    for (const session of document.sessions) {
      expect(session, "no transcript key by default").not.toHaveProperty("transcript")
    }
    expect(text).toContain(planSentinel)
    expect(text).not.toContain(transcriptSentinel)

    // The manifest names every other file, with its true size and checksum.
    const manifest = JSON.parse(read("manifest.json").toString("utf8")) as ArchiveManifest
    expect(manifest.schema_version).toBe("1.5")
    expect(manifest.options).toEqual(document.options)
    expect(manifest.files.map((file) => file.path).sort()).toEqual(
      [...files.keys()].filter((name) => name !== "manifest.json").sort(),
    )
    expect(manifest.files.find((file) => file.path === uploaded.archive_path)?.kind).toBe(
      "document",
    )
    for (const file of manifest.files) {
      const data = read(file.path)
      expect(file.bytes, file.path).toBe(data.length)
      expect(file.sha256, file.path).toBe(createHash("sha256").update(data).digest("hex"))
    }

    // The flat files another system imports: this client's row, and the
    // visit that was billed, with its code. Names are read back through the
    // quoting rules, not split on commas.
    const [client, ...otherClients] = parseCsv(read("clients.csv").toString("utf8"))
    expect(otherClients).toEqual([])
    expect(client).toMatchObject({
      client_id: patient.id,
      first_name: patient.first_name,
      last_name: patient.last_name,
      status: "active",
    })
    expect(Object.keys(client)[0]).toBe("client_id")
    const appointments = parseCsv(read("appointments.csv").toString("utf8"))
    const billed = appointments.find((row) => row.appointment_id === visit.appointmentId)
    expect(billed).toMatchObject({ client_id: patient.id, cpt_codes: VISIT.service_code })
    expect(manifest.files.find((file) => file.path === "clients.csv")?.kind).toBe("csv")

    expect(read("chart.pdf").subarray(0, 4).toString("latin1")).toBe("%PDF")
    expect(read("README.txt").toString("utf8")).toContain("patient.json")
    expect(read("README.txt").toString("utf8")).toContain(
      `Schema version: ${document.schema_version} `,
    )
  })

  test("a message and a PHQ-9 the client sent from the portal are in the archive", async ({
    api,
    signedInPage: page,
  }) => {
    const marker = Date.now().toString(36)
    const messageSentinel = `Could we meet an hour earlier next week ${marker}`

    const { email, phone } = givePortalContactDetails()
    const patient = await givePatient(api, { email, phone, date_of_birth: "1988-11-04" })
    await api.post(`/api/patients/${patient.id}/intake-assignments`, {
      version_id: await defaultIntakeVersion(api),
    })

    // --- as the client, in the portal --------------------------------------
    // The seeded form's third question is the PHQ-9; fillTheFormIn answers
    // it on screen and hands the form in.
    await signInToPortal(page, await givePortalInvitation(api, patient.id, email, phone))
    await openPortalSection(page, "forms")
    await fillTheFormIn(page, `Trouble sleeping ${marker}`)
    // Messages are a section of their own, back through Home.
    await page.getByTestId("portal-shell-nav-home").click()
    await openPortalSection(page, "messaging")

    await page.getByTestId("portal-messaging-start-thread").click()
    await page.getByTestId("portal-messaging-new-thread-subject").fill("Next week")
    await page.getByTestId("portal-messaging-new-thread-body").fill(messageSentinel)
    await page.getByTestId("portal-messaging-new-thread-send").click()
    await expect(page.getByTestId("portal-messaging-thread-view")).toContainText(messageSentinel)

    // --- as the clinician, from the chart ----------------------------------
    await page.goto(`/dashboard/patients/${patient.id}`)
    await expect(
      page.getByRole("heading", { name: `${patient.first_name} ${patient.last_name}` }),
    ).toBeVisible()
    const zip = await exportFromChart(page, "Archive")
    const files = await unzip(zip.bytes)
    const schemaFile = files.get("schema.json")
    const patientFile = files.get("patient.json")
    if (!schemaFile || !patientFile) throw new Error("the archive is missing its data files")

    const validate = exportValidator(JSON.parse(schemaFile.toString("utf8")) as object)
    const document = JSON.parse(patientFile.toString("utf8")) as {
      schema_version: string
      outcome_measures: ExportedMeasure[]
      message_threads: ExportedThread[]
    }
    expect(validate(document), JSON.stringify(validate.errors)).toBe(true)
    expect(document.schema_version).toBe("1.5")

    const phq9 = document.outcome_measures.filter((measure) => measure.instrument === "phq9")
    expect(phq9, "the PHQ-9 the client completed").toHaveLength(1)
    expect(phq9[0]).toMatchObject({ source: "patient_self_report", is_complete: true })
    expect(Object.keys(phq9[0].item_responses ?? {})).toHaveLength(9)

    expect(document.message_threads, "the thread the client started").toHaveLength(1)
    const [thread] = document.message_threads
    expect(thread.subject).toBe("Next week")
    expect(thread.messages.map((message) => [message.sender, message.body])).toEqual([
      ["patient", messageSentinel],
    ])
  })
})

test.describe("patient export billing", () => {
  test("a payment recorded in the chart is in the archive, with the statement beside it", async ({
    api,
    signedInPage: page,
  }) => {
    const patient = await givePatient(api)

    // The payment, recorded the way a clinician records one: from the
    // chart's Billing tab, a cheque with its number.
    await page.goto(`/dashboard/patients/${patient.id}`)
    await chartMenuLink(page, /Billing/).click()
    await page.getByRole("button", { name: "Record payment" }).click()
    await page.getByLabel("Amount").fill("150.00")
    await page.getByRole("combobox", { name: /how it arrived/i }).click()
    await page.getByRole("option", { name: "Check" }).click()
    await page.getByLabel("Check number").fill("1042")
    await page.getByRole("button", { name: "Record payment" }).click()
    await expect(page.getByText("check · 1042")).toBeVisible()

    await page.goto(`/dashboard/patients/${patient.id}`)
    await expect(
      page.getByRole("heading", { name: `${patient.first_name} ${patient.last_name}` }),
    ).toBeVisible()
    const zip = await exportFromChart(page, "Archive")
    const files = await unzip(zip.bytes)
    const schemaFile = files.get("schema.json")
    const patientFile = files.get("patient.json")
    if (!schemaFile || !patientFile) throw new Error("the archive is missing its data files")

    const validate = exportValidator(JSON.parse(schemaFile.toString("utf8")) as object)
    const document = JSON.parse(patientFile.toString("utf8")) as {
      charges: ExportedCharge[]
      coverage: unknown[]
      claims: unknown[]
    }
    expect(validate(document), JSON.stringify(validate.errors)).toBe(true)

    expect(document.charges, "the payment the clinician recorded").toHaveLength(1)
    expect(document.charges[0]).toMatchObject({
      kind: "payment",
      amount_cents: 15000,
      status: "succeeded",
      method: "check",
      payment_reference: "1042",
    })
    expect(document.coverage).toEqual([])
    expect(document.claims).toEqual([])

    // The statement is beside the chart; no claim was filed, so no superbill.
    const statement = files.get("billing/statement.pdf")
    expect(statement, "billing/statement.pdf").toBeTruthy()
    expect(statement?.subarray(0, 4).toString("latin1")).toBe("%PDF")
    expect(files.has("billing/superbill.pdf")).toBe(false)
    const manifest = JSON.parse(
      files.get("manifest.json")?.toString("utf8") ?? "{}",
    ) as ArchiveManifest
    expect(manifest.files.find((file) => file.path === "billing/statement.pdf")?.kind).toBe(
      "statement",
    )
  })
})

interface ExportedCharge {
  kind: string
  amount_cents: number
  status: string
  method: string | null
  payment_reference: string | null
}

interface ExportedMeasure {
  instrument: string
  source: string
  is_complete: boolean
  item_responses: Record<string, number> | null
}

interface ExportedThread {
  subject: string | null
  messages: { sender: string; body: string; attachment_document_ids: string[] }[]
}
