// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { ChevronDown, ChevronUp, Plus, X } from "lucide-react"
import { useId, useState, type ReactNode } from "react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Toggle } from "@/components/settings/ui"
import { ruleOf, type VisibleWhen } from "@/lib/intake/visibility"
import type { Instrument } from "@/types/instruments"
import {
  DISPLAY_ONLY_ITEM_TYPES,
  ITEM_TYPES,
  LABEL_REQUIRED_ITEM_TYPES,
  NO_LABEL_ITEM_TYPES,
  type IntakeItemInput,
  type IntakeVersionDetail,
  type ItemType,
} from "@/types/intakePackets"
import {
  ADD_QUESTION,
  DOCUMENT_TAG,
  HELP_TEXT_FIELD,
  HELP_TEXT_PLACEHOLDER,
  ITEM_TYPE_HINTS,
  ITEM_TYPE_LABELS,
  LABEL_FIELD,
  LABEL_FIELD_OVERRIDE,
  LABEL_OVERRIDE_PLACEHOLDER,
  NO_QUESTIONS,
  PUBLISHED_NOTICE,
  PUBLISH_BUTTON,
  TEMPLATE_ALREADY_ON_FORM,
  labelPlaceholder,
} from "./intakeCopy"
import { AddDocumentPicker } from "./AddDocumentPicker"
import { IntakePreviewButton } from "./IntakePreview"
import { StarterPicker } from "./StarterPicker"
import type { IntakeStarter } from "@/types/intakeDocuments"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import {
  ItemConfigForm,
  type OfferableBlankForm,
  type PublishedDocument,
} from "./ItemConfigForm"
import {
  canBeBranchedOn,
  VisibilityRuleForm,
  type VisibilityTarget,
} from "./VisibilityRuleForm"

interface IntakeItemEditorProps {
  version: IntakeVersionDetail
  onSave: (items: IntakeItemInput[]) => void
  onPublish: () => void
  saving?: boolean
  publishing?: boolean
  /** The questions as a list to read, for a clinician who cannot change the practice's forms. */
  readOnly?: boolean
  /** What the server said when it refused to publish, shown as it said it. */
  publishError?: string | null
  /** The practice's published documents, for a consent item to point at. */
  documents?: PublishedDocument[]
  /** The instruments the engine knows, and what this practice may ask. */
  instruments?: Instrument[]
  /** The practice's blank forms, for a document question to offer. */
  blankForms?: OfferableBlankForm[]
  /** Writing a new document from a consent question; see ItemConfigForm. */
  renderNewDocument?: (choose: (documentKey: string, title?: string) => void) => ReactNode
  /** Which published wording a consent question asks for; see ItemConfigForm. */
  renderVersionPicker?: (
    documentKey: string,
    chosen: string | undefined,
    choose: (versionId: string | undefined) => void,
  ) => ReactNode
  /**
   * Built-ins the practice can add. The ones with a document are offered
   * under Add a document; the rest, which are questions alone, beside Add
   * question.
   */
  starters?: IntakeStarter[]
  /** Adopt one: the practice's copy is published and its items come back. */
  onAdoptStarter?: (key: string) => Promise<IntakeItemInput[]>
  adopting?: boolean
}

function nextKey(label: string, taken: string[]): string {
  const base = label.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "")
  const stem = base && /^[a-z]/.test(base) ? base.slice(0, 60) : "question"
  if (!taken.includes(stem)) return stem
  let n = 2
  while (taken.includes(`${stem}_${n}`)) n += 1
  return `${stem}_${n}`
}

function toInput(items: IntakeVersionDetail["items"]): IntakeItemInput[] {
  return items.map((item) => ({
    key: item.key,
    item_type: item.item_type,
    required: item.required,
    resign_on_new_version: item.resign_on_new_version,
    label: item.label,
    help_text: item.help_text,
    config: item.config,
  }))
}

/**
 * The kinds "Add question" offers. A document has its own button, Add a
 * document, so it is not listed among the questions as well.
 */
const QUESTION_ITEM_TYPES = ITEM_TYPES.filter((type) => type !== "consent_document")

/**
 * What one item is called in the list.
 *
 * The question itself once it has been written, because that is what a
 * practice reading down the form is looking for. For a document with no
 * wording of its own, the document's name, so three documents do not read as
 * three identical rows. Otherwise its type, which is all there is to say
 * about a question nobody has written yet.
 */
function itemHeading(
  item: { label: string | null; item_type: ItemType; config: IntakeItemInput["config"] },
  documents: PublishedDocument[],
): string {
  const label = item.label?.trim()
  if (label) return label
  if (item.item_type === "consent_document") {
    const title = documents.find((d) => d.document_key === item.config.document_key)?.title
    if (title) return title
  }
  return ITEM_TYPE_LABELS[item.item_type] ?? item.item_type
}

function DocumentTag({ itemType }: { itemType: ItemType }) {
  if (itemType !== "consent_document") return null
  return (
    <span className="ml-2 rounded-full border border-border px-1.5 py-0.5 text-[11px] font-medium text-muted-foreground">
      {DOCUMENT_TAG}
    </span>
  )
}

/**
 * The questions above *index* that this one can be shown because of.
 *
 * Above, because a rule may only look backwards — which the server enforces
 * and this is what keeps a practice from writing one it cannot publish.
 */
function earlierThan(items: IntakeItemInput[], index: number): VisibilityTarget[] {
  return items.slice(0, index).filter((item) => canBeBranchedOn(item.item_type))
}

/** The item's settings with its rule set, or with it taken off. */
function withRule(config: IntakeItemInput["config"], rule: VisibleWhen | null) {
  const next = { ...config }
  if (rule === null) delete next.visible_when
  else next.visible_when = rule
  return next
}

/**
 * The part of a publish refusal that belongs beside one question.
 *
 * The server names the question it refused, as `key: what to do about it`,
 * so the message can be shown where the practice has to act rather than at
 * the bottom of a form they then have to search.
 */
function refusalFor(key: string, publishError: string | null | undefined): string | null {
  if (!publishError) return null
  return publishError.startsWith(`${key}: `) ? publishError.slice(key.length + 2) : null
}

/**
 * The question a patient will read, and the line under it.
 *
 * On every type but a heading and a paragraph, which carry their text in
 * their own settings. The engine's own questions get the same two boxes with
 * different wording: theirs is an override of a heading Pablo already has,
 * so an empty box there is the normal case rather than a gap.
 */
function QuestionWording({
  item,
  idPrefix,
  onChange,
}: {
  item: IntakeItemInput
  idPrefix: string
  onChange: (changes: Partial<IntakeItemInput>) => void
}) {
  const people = usePeopleTerm()
  const written = LABEL_REQUIRED_ITEM_TYPES.includes(item.item_type)
  return (
    <>
      <div>
        <Label htmlFor={`${idPrefix}-label`}>
          {written ? LABEL_FIELD : LABEL_FIELD_OVERRIDE}
        </Label>
        <Input
          id={`${idPrefix}-label`}
          value={item.label ?? ""}
          placeholder={written ? labelPlaceholder(people) : LABEL_OVERRIDE_PLACEHOLDER}
          onChange={(e) => onChange({ label: e.target.value || null })}
        />
      </div>
      <div>
        <Label htmlFor={`${idPrefix}-help-text`}>{HELP_TEXT_FIELD}</Label>
        <Input
          id={`${idPrefix}-help-text`}
          value={item.help_text ?? ""}
          placeholder={HELP_TEXT_PLACEHOLDER}
          onChange={(e) => onChange({ help_text: e.target.value || null })}
        />
      </div>
    </>
  )
}

/**
 * The ordered list of questions on one draft version.
 *
 * Held in local state and saved on demand rather than on every keystroke: a
 * practice building a form moves items around and fills settings in out of
 * order, and a save per change would be a request per character.
 *
 * A published version renders read-only with one line saying what to do
 * instead. The server refuses the edit either way; this is so a practice does
 * not type into a box whose contents can never be saved.
 */
export function IntakeItemEditor({
  version,
  onSave,
  onPublish,
  saving,
  publishing,
  readOnly = false,
  publishError,
  documents,
  instruments,
  blankForms,
  renderNewDocument,
  renderVersionPicker,
  starters,
  onAdoptStarter,
  adopting,
}: IntakeItemEditorProps) {
  const [items, setItems] = useState<IntakeItemInput[]>(() => toInput(version.items))
  const [openIndex, setOpenIndex] = useState<number | null>(null)
  const [addType, setAddType] = useState<ItemType>("free_text")
  const [starterNote, setStarterNote] = useState<string | null>(null)
  const [shownVersionId, setShownVersionId] = useState(version.id)
  const editorId = useId()
  const published = version.published_at !== null

  // A different version is a different list, so switching between two of them
  // starts over rather than leaving the previous one's questions on screen
  // under the new one's header. Adjusted during render rather than in an
  // effect, which is React's own answer for state derived from a prop.
  //
  // Keyed on the version id and not on the items, deliberately: a refetch that
  // lands while a practice is editing must not throw away what they typed.
  if (shownVersionId !== version.id) {
    setShownVersionId(version.id)
    setItems(toInput(version.items))
    setOpenIndex(null)
  }

  function patch(index: number, changes: Partial<IntakeItemInput>) {
    setItems((current) => current.map((item, i) => (i === index ? { ...item, ...changes } : item)))
  }

  function move(index: number, delta: number) {
    const target = index + delta
    if (target < 0 || target >= items.length) return
    setItems((current) => {
      const next = [...current]
      ;[next[index], next[target]] = [next[target], next[index]]
      return next
    })
    setOpenIndex(openIndex === index ? target : openIndex)
  }

  function remove(index: number) {
    setItems((current) => current.filter((_, i) => i !== index))
    setOpenIndex(null)
  }

  function add() {
    const key = nextKey(ITEM_TYPE_LABELS[addType] ?? addType, items.map((i) => i.key))
    setItems((current) => [
      ...current,
      {
        key,
        item_type: addType,
        required: !DISPLAY_ONLY_ITEM_TYPES.includes(addType),
        resign_on_new_version: false,
        label: null,
        help_text: null,
        config: {},
      },
    ])
    setOpenIndex(items.length)
  }

  /**
   * Put one of the practice's documents on the packet, opened, so which
   * wording to ask for is right there. A document already on the packet is
   * not added twice.
   */
  function addDocument(document: PublishedDocument) {
    setStarterNote(null)
    if (
      items.some(
        (item) =>
          item.item_type === "consent_document" &&
          item.config.document_key === document.document_key,
      )
    ) {
      setStarterNote(TEMPLATE_ALREADY_ON_FORM)
      return
    }
    const title = document.title.trim()
    const key = nextKey(title || ITEM_TYPE_LABELS.consent_document, items.map((i) => i.key))
    setItems((current) => [
      ...current,
      {
        key,
        item_type: "consent_document",
        required: true,
        resign_on_new_version: false,
        label: title || null,
        help_text: null,
        config: { document_key: document.document_key },
      },
    ])
    setOpenIndex(items.length)
  }

  /**
   * Add a template's items to the end of the form and save it.
   *
   * Saved straight away because adopting the template already published the
   * practice's copy of its document: the form should say so too, without a
   * second step. An item whose name is already on the form is left out, so
   * adding a template twice adds nothing the second time.
   */
  async function addStarter(key: string) {
    if (!onAdoptStarter) return
    setStarterNote(null)
    let adopted: IntakeItemInput[]
    try {
      adopted = await onAdoptStarter(key)
    } catch (error) {
      setStarterNote(error instanceof Error && error.message ? error.message : "That could not be added.")
      return
    }
    const taken = new Set(items.map((item) => item.key))
    const fresh = adopted.filter((item) => !taken.has(item.key))
    if (fresh.length === 0) {
      setStarterNote(TEMPLATE_ALREADY_ON_FORM)
      return
    }
    const next = [...items, ...fresh]
    setItems(next)
    onSave(next)
  }

  if (published || readOnly) {
    return (
      <div className="space-y-3">
        {published && !readOnly && (
          <p className="text-[13px] text-muted-foreground">{PUBLISHED_NOTICE}</p>
        )}
        <ol className="space-y-1">
          {version.items.map((item) => (
            <li key={item.id} className="text-sm text-foreground">
              {itemHeading(item, documents ?? [])}
              <DocumentTag itemType={item.item_type} />
              <span className="ml-2 text-[12.5px] text-muted-foreground">{item.key}</span>
            </li>
          ))}
        </ol>
        {version.items.length > 0 && <IntakePreviewButton items={toInput(version.items)} />}
      </div>
    )
  }

  return (
    <div className="space-y-4">
      {items.length === 0 && <p className="text-[13px] text-muted-foreground">{NO_QUESTIONS}</p>}

      <ol className="space-y-2">
        {items.map((item, index) => {
          const open = openIndex === index
          const displayOnly = DISPLAY_ONLY_ITEM_TYPES.includes(item.item_type)
          return (
            <li key={item.key} className="rounded-xl border border-border p-3">
              <div className="flex items-center justify-between gap-2">
                <button
                  type="button"
                  className="min-w-0 flex-1 text-left"
                  onClick={() => setOpenIndex(open ? null : index)}
                  aria-expanded={open}
                >
                  <div className="text-sm font-semibold text-foreground">
                    {itemHeading(item, documents ?? [])}
                    <DocumentTag itemType={item.item_type} />
                  </div>
                  <div className="mt-0.5 text-[12.5px] text-muted-foreground">{item.key}</div>
                </button>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  aria-label={`Move ${item.key} up`}
                  disabled={index === 0}
                  onClick={() => move(index, -1)}
                >
                  <ChevronUp className="h-4 w-4" aria-hidden="true" />
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  aria-label={`Move ${item.key} down`}
                  disabled={index === items.length - 1}
                  onClick={() => move(index, 1)}
                >
                  <ChevronDown className="h-4 w-4" aria-hidden="true" />
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  aria-label={`Remove ${item.key}`}
                  onClick={() => remove(index)}
                >
                  <X className="h-4 w-4" aria-hidden="true" />
                </Button>
              </div>

              {/* Beside the question the server named, whether it is open or
                  not — a refusal at the foot of a long form is a refusal a
                  practice has to go looking for. */}
              {refusalFor(item.key, publishError) !== null && (
                <p role="alert" className="mt-2 text-[13px] text-destructive">
                  {refusalFor(item.key, publishError)}
                </p>
              )}

              {open && (
                <div className="mt-3 space-y-3 border-t border-border pt-3">
                  <p className="text-[12.5px] text-muted-foreground">
                    {ITEM_TYPE_HINTS[item.item_type]}
                  </p>
                  <div>
                    <Label htmlFor={`${editorId}-${index}-key`}>Name</Label>
                    <Input
                      id={`${editorId}-${index}-key`}
                      value={item.key}
                      onChange={(e) => patch(index, { key: e.target.value })}
                    />
                  </div>
                  {!NO_LABEL_ITEM_TYPES.includes(item.item_type) && (
                    <QuestionWording
                      item={item}
                      idPrefix={`${editorId}-${index}`}
                      onChange={(changes) => patch(index, changes)}
                    />
                  )}
                  <ItemConfigForm
                    itemType={item.item_type}
                    config={item.config}
                    onChange={(config) => patch(index, { config })}
                    idPrefix={`${editorId}-${index}`}
                    documents={documents}
                    instruments={instruments}
                    blankForms={blankForms}
                    renderNewDocument={renderNewDocument}
                    renderVersionPicker={renderVersionPicker}
                  />
                  <VisibilityRuleForm
                    rule={ruleOf(item.config)}
                    earlier={earlierThan(items, index)}
                    onChange={(rule) => patch(index, { config: withRule(item.config, rule) })}
                    idPrefix={`${editorId}-${index}`}
                  />
                  {!displayOnly && (
                    <div className="flex items-center justify-between">
                      <span className="text-sm text-foreground">They have to answer this</span>
                      <Toggle
                        checked={item.required}
                        onChange={(required) => patch(index, { required })}
                        label={`${item.key} has to be answered`}
                      />
                    </div>
                  )}
                </div>
              )}
            </li>
          )
        })}
      </ol>

      <div className="flex items-center gap-2">
        <Select value={addType} onValueChange={(value) => setAddType(value as ItemType)}>
          <SelectTrigger className="w-56" aria-label="Kind of question">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {QUESTION_ITEM_TYPES.map((type) => (
              <SelectItem key={type} value={type}>
                {ITEM_TYPE_LABELS[type] ?? type}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Button type="button" variant="outline" size="sm" onClick={add}>
          <Plus className="mr-1 h-4 w-4" aria-hidden="true" />
          {ADD_QUESTION}
        </Button>
      </div>

      <AddDocumentPicker
        documents={documents ?? []}
        builtIns={(starters ?? []).filter((starter) => starter.has_document)}
        onPickDocument={addDocument}
        onPickBuiltIn={(key) => void addStarter(key)}
        renderNewDocument={renderNewDocument}
        busy={adopting}
      />

      <StarterPicker
        starters={(starters ?? []).filter((starter) => !starter.has_document)}
        onPick={(key) => void addStarter(key)}
        busy={adopting}
      />
      {starterNote && <p className="text-[13px] text-muted-foreground">{starterNote}</p>}

      {/* Whatever the refusal was not about one question: an empty form, a
          document nobody published. Shown here rather than nowhere. */}
      {publishError && !items.some((item) => refusalFor(item.key, publishError) !== null) && (
        <p role="alert" className="text-[13px] text-destructive">
          {publishError}
        </p>
      )}

      <div className="flex items-center gap-2">
        <Button type="button" onClick={() => onSave(items)} disabled={saving}>
          Save
        </Button>
        <Button type="button" variant="outline" onClick={onPublish} disabled={publishing}>
          {PUBLISH_BUTTON}
        </Button>
        {items.length > 0 && <IntakePreviewButton items={items} />}
      </div>
    </div>
  )
}
