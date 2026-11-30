import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link, useParams } from 'react-router'

import { ErrorNotice } from '@/components/ErrorNotice'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input, Textarea } from '@/components/ui/input'
import { ApiError, apiGet, apiSend } from '@/lib/api'
import {
  issuesByPath,
  useVersion,
  type Issue,
  type Report,
  type SyllabusContent,
  type SyllabusVersion,
} from '@/lib/syllabus'

function num(value: string): number | null {
  if (value.trim() === '') return null
  const n = Number(value)
  return Number.isFinite(n) ? n : null
}

function IssueList({ issues }: { issues: Issue[] | undefined }) {
  if (!issues?.length) return null
  return (
    <ul className="space-y-0.5 text-xs">
      {issues.map((i, k) => (
        <li key={k} className={i.severity === 'error' ? 'text-red-700' : 'text-amber-800'}>
          {i.severity === 'error' ? '✕ ' : '! '}
          {i.message}
        </li>
      ))}
    </ul>
  )
}

/** Source PDF beside the editor (owner only; short-lived signed URL). */
function SourcePdf({ documentId }: { documentId: string }) {
  const url = useQuery({
    queryKey: ['view-url', documentId],
    queryFn: () => apiGet<{ url: string; expires_in: number }>(`/source-documents/${documentId}/view-url`),
    staleTime: 4 * 60 * 1000,
    retry: false,
  })
  if (url.error) {
    return <p className="text-sm text-muted-foreground">The source document is visible to the assigned faculty only.</p>
  }
  if (!url.data) return <p className="text-sm text-muted-foreground">Loading the PDF…</p>
  return (
    <div className="flex h-full flex-col gap-2">
      <a className="text-sm underline" href={url.data.url} target="_blank" rel="noreferrer">
        Open the PDF in a new tab
      </a>
      <iframe title="Source syllabus" src={url.data.url} className="min-h-[70vh] w-full flex-1 rounded-md border border-border" />
    </div>
  )
}

function Editor({ version }: { version: SyllabusVersion }) {
  const queryClient = useQueryClient()
  const [draft, setDraft] = useState<SyllabusContent>(version.content)
  const [dirty, setDirty] = useState(false)
  const [serverReport, setServerReport] = useState<Report | null>(version.validation_report)
  const [acknowledged, setAcknowledged] = useState(false)
  const readOnly = !version.can_edit
  const issues = issuesByPath(serverReport)

  function update(change: (c: SyllabusContent) => void) {
    setDraft((prev) => {
      const next = structuredClone(prev)
      change(next)
      return next
    })
    setDirty(true)
  }

  const save = useMutation({
    mutationFn: () => apiSend<SyllabusVersion>('PUT', `/syllabus-versions/${version.id}/content`, draft),
    onSuccess: (saved) => {
      setDirty(false)
      setServerReport(saved.validation_report)
      queryClient.setQueryData(['syllabus-version', version.id], saved)
    },
  })
  const confirm = useMutation({
    mutationFn: () =>
      apiSend<SyllabusVersion>('POST', `/syllabus-versions/${version.id}/confirm`, {
        acknowledge_course_code_mismatch: acknowledged,
      }),
    onSuccess: (saved) => queryClient.setQueryData(['syllabus-version', version.id], saved),
    onError: (e) => {
      if (e instanceof ApiError && e.code === 'VALIDATION_FAILED') {
        setServerReport((e.body as { detail: { report: Report } }).detail.report)
      }
    },
  })
  const newVersion = useMutation({
    mutationFn: () => apiSend<SyllabusVersion>('POST', `/syllabus-versions/${version.id}/new-version`),
    onSuccess: (created) => {
      void queryClient.invalidateQueries({ queryKey: ['syllabus-versions', version.offering_id] })
      window.location.assign(`/syllabus/${created.id}`)
    },
  })

  const errors = serverReport?.issues.filter((i) => i.severity === 'error').length ?? 0
  const general = [...issues.entries()]
    .filter(([path]) => !/^(units|course_outcomes)\[/.test(path))
    .flatMap(([, list]) => list)
  const totalHours = draft.units.flatMap((u) => u.topics).reduce((s, t) => s + (t.hours ?? 0), 0)
  const needsAck = serverReport?.issues.some((i) => i.code === 'COURSE_CODE_MISMATCH') ?? false
  const canConfirm =
    version.status === 'draft' &&
    version.can_edit &&
    !dirty &&
    serverReport?.passed === true &&
    (!needsAck || acknowledged)

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center gap-2">
        <Badge variant={version.status === 'locked' ? 'success' : 'default'}>{version.status}</Badge>
        {serverReport && (serverReport.passed ? <Badge variant="success">Checks pass</Badge> : <Badge variant="error">{errors} to fix</Badge>)}
        {dirty && <Badge variant="warning">Unsaved changes</Badge>}
        <span className="ml-auto flex gap-2">
          {version.can_edit && (
            <Button size="sm" variant="outline" onClick={() => save.mutate()} disabled={!dirty || save.isPending}>
              {save.isPending ? 'Saving…' : 'Save changes'}
            </Button>
          )}
          {version.status === 'draft' && version.can_edit && (
            <Button size="sm" onClick={() => confirm.mutate()} disabled={!canConfirm || confirm.isPending}>
              Confirm syllabus
            </Button>
          )}
          {version.status === 'locked' && (
            <Button size="sm" variant="outline" onClick={() => newVersion.mutate()} disabled={newVersion.isPending}>
              Make changes (new version)
            </Button>
          )}
        </span>
      </div>
      {version.status === 'draft' && version.can_edit && !canConfirm && (
        <p className="text-xs text-muted-foreground">
          {dirty ? 'Save your changes; the checks run again on the server.' : 'Confirm is available once every error is fixed.'}
        </p>
      )}
      {version.status === 'draft' && version.can_edit && needsAck && (
        <label className="flex items-start gap-2 rounded-md border border-amber-300 bg-amber-50 p-3 text-sm">
          <input
            type="checkbox"
            className="mt-0.5"
            checked={acknowledged}
            onChange={(e) => setAcknowledged(e.target.checked)}
          />
          <span>
            The course code in the document ({draft.course_code ?? 'none'}) differs from this
            offering ({version.offering_course_code}). I have checked that this is the right syllabus.
          </span>
        </label>
      )}
      {version.status === 'locked' && (
        <p className="flex gap-4">
          <Link className="text-sm underline" to={`/syllabus/${version.id}/co-po`}>
            CO–PO matrix for this syllabus →
          </Link>
          <Link className="text-sm underline" to={`/syllabus/${version.id}/resources`}>
            Learning resources →
          </Link>
        </p>
      )}
      {version.status === 'locked' && (
        <p className="text-sm text-muted-foreground">Confirmed and locked. Changes go into a new version.</p>
      )}
      {[save.error, confirm.error, newVersion.error].map((e, k) => (e ? <ErrorNotice key={k} error={e} /> : null))}
      <IssueList issues={general} />

      <div className="grid gap-3 sm:grid-cols-3">
        <label className="space-y-1 text-sm">
          <span>Course code</span>
          <Input value={draft.course_code ?? ''} disabled={readOnly} onChange={(e) => update((c) => void (c.course_code = e.target.value || null))} />
        </label>
        <label className="space-y-1 text-sm sm:col-span-2">
          <span>Course title</span>
          <Input value={draft.course_title ?? ''} disabled={readOnly} onChange={(e) => update((c) => void (c.course_title = e.target.value || null))} />
        </label>
        <label className="space-y-1 text-sm">
          <span>Printed total hours</span>
          <Input inputMode="decimal" value={draft.printed_total_hours ?? ''} disabled={readOnly} onChange={(e) => update((c) => void (c.printed_total_hours = num(e.target.value)))} />
        </label>
        <p className="self-end text-sm text-muted-foreground sm:col-span-2">Topic hours add up to {totalHours}.</p>
      </div>

      <div className="space-y-3">
        <h2 className="font-medium">Units and topics</h2>
        {draft.units.map((unit, i) => (
          <div key={i} className="space-y-2 rounded-md border border-border p-3">
            <div className="grid grid-cols-[4rem_1fr_5rem_auto] items-center gap-2">
              <Input aria-label={`Unit ${i + 1} number`} inputMode="numeric" value={unit.number ?? ''} disabled={readOnly} onChange={(e) => update((c) => void (c.units[i].number = num(e.target.value)))} />
              <Input aria-label={`Unit ${i + 1} title`} value={unit.title} disabled={readOnly} onChange={(e) => update((c) => void (c.units[i].title = e.target.value))} />
              <Input aria-label={`Unit ${i + 1} hours`} inputMode="decimal" placeholder="hours" value={unit.hours ?? ''} disabled={readOnly} onChange={(e) => update((c) => void (c.units[i].hours = num(e.target.value)))} />
              {!readOnly && (
                <Button size="sm" variant="outline" onClick={() => update((c) => void c.units.splice(i, 1))}>
                  Remove unit
                </Button>
              )}
            </div>
            <IssueList issues={issues.get(`units[${i}]`)} />
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left text-xs text-muted-foreground">
                  <th className="w-8 font-normal">#</th>
                  <th className="font-normal">Topic</th>
                  <th className="w-24 font-normal">Hours</th>
                  <th className="w-8" />
                </tr>
              </thead>
              <tbody>
                {unit.topics.map((topic, j) => (
                  <tr key={j} className="align-top">
                    <td className="py-1 text-xs text-muted-foreground">{j + 1}</td>
                    <td className="py-1 pr-2">
                      <Input aria-label={`Unit ${i + 1} topic ${j + 1}`} value={topic.title} disabled={readOnly} onChange={(e) => update((c) => void (c.units[i].topics[j].title = e.target.value))} />
                      <IssueList issues={issues.get(`units[${i}].topics[${j}]`)} />
                    </td>
                    <td className="py-1 pr-2">
                      <Input aria-label={`Unit ${i + 1} topic ${j + 1} hours`} inputMode="decimal" value={topic.hours ?? ''} disabled={readOnly} onChange={(e) => update((c) => void (c.units[i].topics[j].hours = num(e.target.value)))} />
                    </td>
                    <td className="py-1">
                      {!readOnly && (
                        <button type="button" aria-label="Remove topic" className="text-muted-foreground" onClick={() => update((c) => void c.units[i].topics.splice(j, 1))}>
                          ✕
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {!readOnly && (
              <Button size="sm" variant="outline" onClick={() => update((c) => void c.units[i].topics.push({ title: '', hours: null }))}>
                Add topic
              </Button>
            )}
          </div>
        ))}
        {!readOnly && (
          <Button size="sm" variant="outline" onClick={() => update((c) => void c.units.push({ number: c.units.length + 1, title: '', hours: null, topics: [] }))}>
            Add unit
          </Button>
        )}
      </div>

      <div className="space-y-2">
        <h2 className="font-medium">Course outcomes</h2>
        {draft.course_outcomes.map((co, k) => (
          <div key={k} className="grid grid-cols-[5rem_1fr_auto] items-start gap-2">
            <Input aria-label={`Outcome ${k + 1} code`} value={co.code} disabled={readOnly} onChange={(e) => update((c) => void (c.course_outcomes[k].code = e.target.value))} />
            <div>
              <Textarea aria-label={`Outcome ${k + 1} statement`} rows={2} value={co.statement} disabled={readOnly} onChange={(e) => update((c) => void (c.course_outcomes[k].statement = e.target.value))} />
              <IssueList issues={issues.get(`course_outcomes[${k}]`)} />
            </div>
            {!readOnly && (
              <button type="button" aria-label="Remove outcome" className="pt-1 text-muted-foreground" onClick={() => update((c) => void c.course_outcomes.splice(k, 1))}>
                ✕
              </button>
            )}
          </div>
        ))}
        {!readOnly && (
          <Button size="sm" variant="outline" onClick={() => update((c) => void c.course_outcomes.push({ code: `CO${c.course_outcomes.length + 1}`, statement: '' }))}>
            Add outcome
          </Button>
        )}
      </div>

      {(draft.textbooks.length > 0 || draft.reference_books.length > 0) && (
        <div className="space-y-1 text-sm">
          <h2 className="font-medium">Books</h2>
          <ul className="list-inside list-disc text-muted-foreground">
            {draft.textbooks.map((b, k) => <li key={`t${k}`}>Textbook: {b}</li>)}
            {draft.reference_books.map((b, k) => <li key={`r${k}`}>Reference: {b}</li>)}
          </ul>
        </div>
      )}
    </div>
  )
}

/** Review screen: editable extraction on the left, source PDF on the right. */
export function SyllabusReviewPage() {
  const { versionId = '' } = useParams()
  const version = useVersion(versionId)

  if (version.error) return <ErrorNotice error={version.error} />
  if (!version.data) return <p className="text-sm text-muted-foreground">Loading…</p>
  const v = version.data

  return (
    <section className="space-y-4">
      <div className="space-y-1">
        <Link to={`/offerings/${v.offering_id}`} className="text-sm underline">
          ← Offering {v.offering_course_code}
        </Link>
        <h1 className="text-xl font-semibold">Syllabus, version {v.version}</h1>
        {v.source_document?.is_scanned && (
          <p className="text-xs text-muted-foreground">The PDF has no text layer (scanned); check the extraction carefully.</p>
        )}
      </div>
      <div className="grid gap-6 lg:grid-cols-2">
        <Editor key={`${v.id}-${v.status}`} version={v} />
        {v.source_document && v.can_edit !== undefined ? <SourcePdf documentId={v.source_document.id} /> : null}
      </div>
    </section>
  )
}
