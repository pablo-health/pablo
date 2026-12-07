// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The eligibility refresh, as a practice admin runs it at the start of a
 * plan year: download the insurance template, fill it in for the clients
 * already in Pablo, upload it, and see each plan on the client's chart.
 *
 * Six clients, one per answer the refresh must sort: active with a copay,
 * inactive, plan changed, a failed check, a behavioral carve-out, and prior
 * authorization required. The member ids name the answer so the run that
 * follows can be read against them.
 *
 * Only the import is here. The batch run and its report need the fake
 * clearinghouse to answer batch checks per member id (PABLO-tzfh.7); until
 * then the adapter refuses a batch, so a run stops at its first pass.
 *
 * In a practice of its own (fixtures/freshPractice.ts, "refresh"): a refresh
 * reads every active client with coverage, so clients other specs insure
 * would land in its report. Names carry a per-run tag, because the import
 * matches a row by name and date of birth and a re-run on the same stack
 * would otherwise match the clients the last run made.
 */

import { readFile } from "node:fs/promises"
import { expect, test } from "../fixtures/auth"
import { parseCsv } from "../fixtures/csv"
import { signInToFreshPractice, type FreshPractice } from "../fixtures/freshPractice"
import { givePatient } from "../fixtures/scenarios"

test.describe.configure({ mode: "serial", retries: 0 })

const IMPORT_URL = "/dashboard/settings/import"
const TAG = Date.now().toString(36).toUpperCase()

const COLUMNS = [
  "First Name",
  "Last Name",
  "Date of Birth",
  "Payer Name",
  "Payer ID",
  "Member ID",
  "Group Number",
  "Plan Name",
  "Relationship",
  "Subscriber First Name",
  "Subscriber Last Name",
  "Subscriber Date of Birth",
] as const

interface Scenario {
  first: string
  dob: string
  memberId: string
  relationship: "self" | "child"
}

/** One client per answer the refresh sorts; the member id says which. */
const SCENARIOS: Scenario[] = [
  { first: "Active", dob: "1984-02-11", memberId: "ACTIVECOPAY", relationship: "self" },
  { first: "Inactive", dob: "1979-07-30", memberId: "INACTIVE", relationship: "self" },
  { first: "Changed", dob: "1991-11-05", memberId: "PLANCHANGED", relationship: "self" },
  { first: "Failed", dob: "1988-04-22", memberId: "AAA72", relationship: "self" },
  { first: "Carveout", dob: "1975-09-14", memberId: "CARVEOUT", relationship: "self" },
  { first: "Prior", dob: "2009-01-19", memberId: "PRIORAUTH", relationship: "child" },
]

const lastName = `Refresh${TAG}`
const memberIdOf = (s: Scenario): string => `${s.memberId}${TAG}`

function csvField(value: string): string {
  return /[",\r\n]/.test(value) ? `"${value.replaceAll('"', '""')}"` : value
}

function rowFor(s: Scenario): Record<(typeof COLUMNS)[number], string> {
  const dependent = s.relationship !== "self"
  return {
    "First Name": s.first,
    "Last Name": lastName,
    "Date of Birth": s.dob,
    "Payer Name": "Stedi Test Payer",
    "Payer ID": "STEDI",
    "Member ID": memberIdOf(s),
    "Group Number": "GRP-1001",
    "Plan Name": "Test PPO",
    Relationship: s.relationship,
    "Subscriber First Name": dependent ? "Parent" : "",
    "Subscriber Last Name": dependent ? lastName : "",
    "Subscriber Date of Birth": dependent ? "1978-03-03" : "",
  }
}

let admin: FreshPractice
const patientIds = new Map<string, string>()

test.beforeAll(async ({ browser }) => {
  admin = await signInToFreshPractice(browser, "refresh")
  for (const s of SCENARIOS) {
    const patient = await givePatient(admin.api, {
      first_name: s.first,
      last_name: lastName,
      date_of_birth: s.dob,
    })
    patientIds.set(s.first, patient.id)
  }
})

test.afterAll(async () => {
  await admin?.context.close()
})

test("an admin fills in the insurance template and each client's chart shows the plan", async () => {
  const page = admin.page
  await page.goto(IMPORT_URL)

  // The template is the file to fill in: these columns, then a made-up example.
  const download = page.waitForEvent("download")
  await page.getByTestId("coverage-import-template").click()
  const template = (await readFile(await (await download).path())).toString("utf8")
  const [example, ...more] = parseCsv(template)
  expect(Object.keys(example), "the template's header").toEqual([...COLUMNS])
  expect(more, "the template holds one example row").toHaveLength(0)

  // Filled in the way a spreadsheet saves it: the example row replaced by the six.
  const lines = [COLUMNS.join(",")]
  for (const s of SCENARIOS) {
    const row = rowFor(s)
    lines.push(COLUMNS.map((c) => csvField(row[c])).join(","))
  }
  await page.getByTestId("coverage-import-input").setInputFiles({
    name: "insurance-on-file.csv",
    mimeType: "text/csv",
    buffer: Buffer.from(`${lines.join("\r\n")}\r\n`, "utf8"),
  })

  const result = page.getByTestId("coverage-import-result")
  await expect(result).toContainText("Insurance added or updated for 6 ")
  await expect(page.getByTestId("coverage-import-rejected")).toHaveCount(0)

  // Each plan is on its own client's chart, with the ids from the file.
  for (const s of SCENARIOS) {
    const id = patientIds.get(s.first)
    await page.goto(`/dashboard/patients/${id}?tab=billing`)
    const insurance = page.getByRole("region", { name: "Insurance" })
    await expect(insurance.getByText("Stedi Test Payer")).toBeVisible()
    await expect(insurance.getByText(memberIdOf(s), { exact: true })).toBeVisible()
    await expect(insurance).toContainText(
      s.relationship === "self" ? "Self" : `Child — Parent ${lastName}`,
    )
  }

  // A second upload of the same file has nothing new to add.
  await page.goto(IMPORT_URL)
  await page.getByTestId("coverage-import-input").setInputFiles({
    name: "insurance-on-file.csv",
    mimeType: "text/csv",
    buffer: Buffer.from(`${lines.join("\r\n")}\r\n`, "utf8"),
  })
  await expect(page.getByTestId("coverage-import-result")).toContainText(
    "6 had nothing new to add.",
  )
})
