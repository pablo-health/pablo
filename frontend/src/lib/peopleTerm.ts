// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Whether the app says "clients" or "patients" to a clinician.
 *
 * Therapists usually say clients; prescribers usually say patients. The
 * backend decides which one a clinician sees (their own choice, then what
 * their clinician type and licenses suggest, then the practice default, then
 * "clients") and every screen a
 * clinician reads takes the word from `usePeopleTerm()` rather than spelling
 * it out. `peopleTermGuard.test.ts` fails on a new hard-coded one.
 *
 * The same term picks the word for a visit: clients have sessions, patients
 * have appointments (`sessionWords`, `useSessionWords()`), and
 * `sessionTermGuard.test.ts` fails on a hard-coded "session".
 *
 * Only the words change. URLs, API paths and identifiers stay "patient" and
 * "session".
 */

export type PeopleTerm = "clients" | "patients"

export const DEFAULT_PEOPLE_TERM: PeopleTerm = "clients"

/** The word in each form a sentence needs: `one`/`many` lower case, `One`/`Many` capitalised. */
export interface PeopleWords {
  term: PeopleTerm
  one: string
  many: string
  One: string
  Many: string
}

const capitalise = (word: string) => word.charAt(0).toUpperCase() + word.slice(1)

export function peopleWords(term: PeopleTerm): PeopleWords {
  const many = term
  const one = term.slice(0, -1)
  return { term, one, many, One: capitalise(one), Many: capitalise(many) }
}

/** The word for a visit, in each form a sentence needs. `aOne` carries its article. */
export interface SessionWords {
  one: string
  many: string
  One: string
  Many: string
  aOne: string
}

/** `sessionWords("patients").aOne === "an appointment"`; clients keep "session". */
export function sessionWords(term: PeopleTerm): SessionWords {
  const one = term === "patients" ? "appointment" : "session"
  return {
    one,
    many: `${one}s`,
    One: capitalise(one),
    Many: capitalise(`${one}s`),
    // session-term-ok: the helper itself
    aOne: term === "patients" ? "an appointment" : "a session",
  }
}

/**
 * Fill `{person}`, `{Person}`, `{people}`, `{People}` and the visit's
 * `{session}`, `{Session}`, `{sessions}`, `{Sessions}`, `{aSession}` in a string.
 *
 * For copy kept as data rather than JSX, like the settings registry and the
 * sidebar, where a downstream build may also supply plain strings. Text with
 * no placeholder comes back unchanged.
 */
export function sayPeople(text: string, people: PeopleWords): string {
  const visit = sessionWords(people.term)
  const forms: Record<string, string> = {
    person: people.one,
    Person: people.One,
    people: people.many,
    People: people.Many,
    session: visit.one,
    Session: visit.One,
    sessions: visit.many,
    Sessions: visit.Many,
    aSession: visit.aOne,
  }
  return text.replace(
    /\{(person|Person|people|People|session|Session|sessions|Sessions|aSession)\}/g,
    (_, key: string) => forms[key],
  )
}
