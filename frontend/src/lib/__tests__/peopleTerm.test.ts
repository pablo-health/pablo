// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, expect, it } from "vitest"
import { peopleWords, sayPeople, sessionWords } from "@/lib/peopleTerm"

describe("peopleWords", () => {
  it("gives every form of each word", () => {
    expect(peopleWords("clients")).toMatchObject({ one: "client", many: "clients", One: "Client", Many: "Clients" })
    expect(peopleWords("patients")).toMatchObject({ one: "patient", many: "patients", One: "Patient", Many: "Patients" })
  })
})

describe("sessionWords", () => {
  it("says sessions to a practice that says clients and appointments to one that says patients", () => {
    expect(sessionWords("clients")).toEqual({
      one: "session",
      many: "sessions",
      One: "Session",
      Many: "Sessions",
      aOne: "a session",
    })
    expect(sessionWords("patients")).toEqual({
      one: "appointment",
      many: "appointments",
      One: "Appointment",
      Many: "Appointments",
      aOne: "an appointment",
    })
  })
})

describe("sayPeople", () => {
  it("fills each placeholder in the clinician's word", () => {
    expect(sayPeople("{People}: new {people}, one {person}, {Person} portal", peopleWords("patients"))).toBe(
      "Patients: new patients, one patient, Patient portal",
    )
  })

  it("fills the visit's placeholders from the same word", () => {
    const text = "{Sessions} with {people}: book {aSession}, one {session}, {Session} type, past {sessions}"
    expect(sayPeople(text, peopleWords("patients"))).toBe(
      "Appointments with patients: book an appointment, one appointment, Appointment type, past appointments",
    )
    expect(sayPeople(text, peopleWords("clients"))).toBe(
      "Sessions with clients: book a session, one session, Session type, past sessions",
    )
  })

  it("leaves text without a placeholder alone", () => {
    expect(sayPeople("Supervision", peopleWords("clients"))).toBe("Supervision")
  })
})
