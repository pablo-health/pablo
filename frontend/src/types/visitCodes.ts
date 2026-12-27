// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** A visit's billing codes and any open billing question signing left on it. */
export interface VisitCodes {
  service_code: string | null
  add_on_code: string | null
  codes_source: "booking" | "note" | "hand"
  note_em_code: string | null
  note_add_on_code: string | null
  billing_question: "add_on_undecided" | "code_undecided" | null
  /** For `code_undecided`: the computed code, then the one the note states. */
  billing_question_codes: string[] | null
  codes_reopened: boolean
  /** Whether the caller may answer the question or set the codes. */
  may_choose: boolean
}

export interface SetVisitCodesRequest {
  service_code: string
  /** `null` for no add-on. */
  add_on_code: string | null
}
