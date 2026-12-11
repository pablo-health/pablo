// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The eligibility refresh, as a practice admin runs it at the start of a
 * plan year: download the insurance template, fill it in for the clients
 * already in Pablo, upload it, and see each plan on the client's chart.
 *
 * Then the refresh itself: start it, watch every pass come back, and read the
 * report, each client in the group that says what to do.
 *
 * One client per answer the fake clearinghouse gives by member id prefix
 * (SCENARIOS in scripts/fake_clearinghouse_eligibility.py): active with a
 * $15 mental health copay, inactive, plan changed, a failed check, a behavioral carve-out
 * whose administrator payer search finds, one it does not, thin mental
 * health benefits answered on a second service type, and prior authorization
 * required. Between them they reach all three passes.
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
import { givePatient, givePracticeReadyToBill } from "../fixtures/scenarios"

test.describe.configure({ mode: "serial", retries: 0 })

const IMPORT_URL = "/dashboard/settings/import"
const REFRESH_URL = "/dashboard/settings/refresh-eligibility"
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

type Group =
  | "coverage_ended"
  | "plan_changed"
  | "check_failed"
  | "carveout"
  | "authorization"
  | "active"

interface Scenario {
  first: string
  dob: string
  memberId: string
  relationship: "self" | "child"
  /** The report group the client must be listed in, and what the row says. */
  group: Group
  action: RegExp
  answeredBy?: string
}

/**
 * What a client pays, as the report reads it from the captured active 271
 * (eligibility_271_active.json). The capture's copays are scoped to other
 * service types (physical therapy, specialist, urgent care), which the summary
 * never reads for a psychotherapy visit, so its only amount is the plan-level
 * deductible: $0 left. The CARVEOUT administrator's pass and THINMH's A6 pass
 * answer with that 271. ACTIVECOPAY's answer also scopes the capture's $15
 * per-visit copay to mental health, so the copay reaches the report end to
 * end: parsed, stored and rendered.
 */
const DEDUCTIBLE = String.raw`Deductible \$0\.00 left\.`
const COPAY_ACTION = new RegExp(
  String.raw`^Plan active as of [^ ]+\. Collect copay of \$15\.00\. ${DEDUCTIBLE}$`,
)
const ACTIVE_ACTION = new RegExp(String.raw`^Plan active as of [^ ]+\. ${DEDUCTIBLE}$`)
const CARVEOUT_ACTION = new RegExp(
  String.raw`^Mental health is handled by EXAMPLE BEHAVIORAL HEALTH\. ${DEDUCTIBLE}$`,
)

/** One client per answer the refresh sorts; the member id says which. */
const SCENARIOS: Scenario[] = [
  {
    first: "Active",
    dob: "1984-02-11",
    memberId: "ACTIVECOPAY",
    relationship: "self",
    group: "active",
    action: COPAY_ACTION,
    answeredBy: "Answered on the first check",
  },
  {
    first: "Inactive",
    dob: "1979-07-30",
    memberId: "INACTIVE",
    relationship: "self",
    group: "coverage_ended",
    action: /^Ask for the new card\.$/,
  },
  {
    first: "Changed",
    dob: "1991-11-05",
    memberId: "PLANCHANGED",
    relationship: "self",
    group: "plan_changed",
    action: /^Update the plan on file to Silver Plan PPO\.$/,
  },
  {
    first: "Failed",
    dob: "1988-04-22",
    memberId: "AAA72",
    relationship: "self",
    group: "check_failed",
    action: /^Member ID not found: check the card\.$/,
  },
  {
    first: "Carveout",
    dob: "1975-09-14",
    memberId: "CARVEOUT",
    relationship: "self",
    group: "carveout",
    action: CARVEOUT_ACTION,
    answeredBy: "Answered by the mental-health administrator",
  },
  {
    first: "Unlisted",
    dob: "1982-06-03",
    memberId: "CARVEOUTNOADMIN",
    relationship: "self",
    group: "carveout",
    action: /^Mental health is handled by UNLISTED BEHAVIORAL HEALTH\. Check by phone\.$/,
  },
  {
    first: "Thin",
    dob: "1990-12-12",
    memberId: "THINMH",
    relationship: "self",
    group: "active",
    action: ACTIVE_ACTION,
    answeredBy: "Answered on a second service type",
  },
  {
    first: "Prior",
    dob: "2009-01-19",
    memberId: "PRIORAUTH",
    relationship: "child",
    group: "authorization",
    action: /^Get an authorization before the next session\.$/,
  },
]

/**
 * The plan on file, as the card would read. The report lists a client under
 * "Plan changed" when the payer's plan name differs from this one, so it is the
 * plan the fake's active 271 names (eligibility_271_active.json, planDetails).
 * PLANCHANGED's 271 answers with another plan, which is what moves that client.
 */
const PLAN_ON_FILE = "Gold Plan HMO"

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
    "Plan Name": PLAN_ON_FILE,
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
  // A check is asked under the practice's NPI; without one, start is refused.
  await givePracticeReadyToBill(admin.api)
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
  await expect(result).toContainText(`Insurance added or updated for ${SCENARIOS.length} `)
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
    `${SCENARIOS.length} had nothing new to add.`,
  )
})

test("the refresh checks every plan and the report says whom to contact and why", async () => {
  test.setTimeout(240_000)
  const page = admin.page
  await page.goto(REFRESH_URL)
  await page.getByRole("button", { name: "Refresh eligibility" }).click()

  // Progress shows while checks are out; the report replaces it when every
  // pass is back. The fake settles a batch on its second status read.
  const report = page.getByTestId("refresh-report")
  await expect(report).toBeVisible({ timeout: 180_000 })
  await expect(report).not.toContainText("This refresh stopped before every check came back.")

  for (const s of SCENARIOS) {
    const name = `${s.first} ${lastName}`
    const row = report
      .getByTestId(`refresh-group-${s.group}`)
      .getByTestId("refresh-row")
      .filter({ has: page.getByRole("link", { name, exact: true }) })
    await expect(row, `${s.memberId} is listed under ${s.group}`).toHaveCount(1)
    await expect(row.locator("p").first(), `${s.memberId}'s action`).toHaveText(s.action)
    if (s.answeredBy) await expect(row).toContainText(s.answeredBy)
  }
  // Each client once, in one group, however many passes asked about it.
  await expect(
    report.getByTestId("refresh-row").filter({ hasText: lastName }),
  ).toHaveCount(SCENARIOS.length)

  // In-app only: nothing on the page exports, prints or sends the report.
  // The card the report sits in, not the settings nav (which links to the
  // practice export, a different thing).
  const card = report.locator("xpath=..")
  await expect(card.getByRole("button", { name: /export|download|print|email|send/i })).toHaveCount(0)
  await expect(card.getByRole("link", { name: /export|download|print|email|send/i })).toHaveCount(0)
})
