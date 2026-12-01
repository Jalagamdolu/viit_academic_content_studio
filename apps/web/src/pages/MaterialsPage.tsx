import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router'

import { ErrorNotice } from '@/components/ErrorNotice'
import { JobStatus } from '@/components/JobStatus'
import { OutputsPanel } from '@/components/OutputsPanel'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { apiGet, apiSend, apiUpload } from '@/lib/api'
import { FINISHED, useJob } from '@/lib/syllabus'

type Source = { id: string; title: string; status: string; pages: number | null; chunks: number | null; error_code: string | null }
type Summary = { id: string; version: number; topic: string; status: string }
type View = {
  offering_id: string
  syllabus_version_id: string | null
  units: { id: string; number: number | null; title: string }[]
  sources: Source[]
  materials: Summary[]
  can_upload: boolean
  can_generate: boolean
}
type Note = { heading: string; body: string; cites: string[] }
type Slide = { title: string; bullets: string[]; cites: string[] }
type Mcq = { question: string; options: string[]; answer_index: number; explanation: string; cites: string[] }
type Content = { notes: Note[]; slides: Slide[]; quiz: Mcq[] }
type Material = {
  id: string
  offering_id: string
  version: number
  status: string
  topic: string
  content: Content
  sources: { key: string; source_title: string; page: number | null; excerpt: string }[]
  report: { passed: boolean; issues: { code: string; severity: string; message: string; path: string }[] }
  form_link: string | null
  can_edit: boolean
  can_submit: boolean
  can_review: boolean
  can_release: boolean
}

const STATUS_BADGE: Record<string, 'success' | 'warning' | 'error' | 'default'> = {
  ready: 'success',
  pending: 'default',
  no_text: 'warning',
  failed: 'error',
}

/** Course PDFs (the material the AI may use) and lecture materials for one offering. */
export function MaterialsPage() {
  const { offeringId = '' } = useParams()
  const queryClient = useQueryClient()
  const key = ['materials', offeringId]
  const view = useQuery({ queryKey: key, queryFn: () => apiGet<View>(`/offerings/${offeringId}/materials`) })
  const [jobId, setJobId] = useState<string | null>(null)
  const [progress, setProgress] = useState(0)
  const [topic, setTopic] = useState('')
  const [unitId, setUnitId] = useState('')
  const job = useJob(jobId)
  const finished = job.data && FINISHED.includes(job.data.status)
  useEffect(() => {
    if (finished) void queryClient.invalidateQueries({ queryKey: ['materials', offeringId] })
  }, [finished, offeringId, queryClient])

  const upload = useMutation({
    mutationFn: (file: File) => apiUpload<{ job_id: string }>(`/offerings/${offeringId}/materials/uploads`, file, setProgress),
    onSuccess: (r) => {
      setJobId(r.body.job_id)
      void queryClient.invalidateQueries({ queryKey: key })
    },
  })
  const generate = useMutation({
    mutationFn: () =>
      apiSend<{ job_id: string }>('POST', `/offerings/${offeringId}/materials/generate`, {
        syllabus_version_id: view.data?.syllabus_version_id,
        unit_id: unitId || null,
        topic,
      }),
    onSuccess: (r) => setJobId(r.job_id),
  })

  if (view.error) return <ErrorNotice error={view.error} />
  if (!view.data) return <p className="text-sm text-muted-foreground">Loading…</p>
  const v = view.data
  const created = job.data?.result.lecture_material_id
  return (
    <section className="max-w-3xl space-y-5">
      <div className="space-y-1">
        <Link to={`/offerings/${offeringId}`} className="text-sm underline">
          ← Offering
        </Link>
        <h1 className="text-xl font-semibold">Lecture material</h1>
        <p className="text-sm text-muted-foreground">
          Notes, a slide outline and a quiz drafted only from the course PDFs below, with sources cited.
        </p>
      </div>
      <div className="space-y-2">
        <h2 className="font-medium">Course PDFs</h2>
        <ul className="space-y-1 text-sm">
          {v.sources.map((s) => (
            <li key={s.id}>
              {s.title} <Badge variant={STATUS_BADGE[s.status] ?? 'default'}>{s.status.replace('_', ' ')}</Badge>{' '}
              {s.pages != null && `${s.pages} pages, ${s.chunks ?? 0} passages`}
              {s.status === 'no_text' && ' (scanned PDFs are not supported yet)'}
            </li>
          ))}
          {v.sources.length === 0 && <li className="text-muted-foreground">No PDFs yet.</li>}
        </ul>
        {v.can_upload && (
          <label className="block text-sm">
            Add a PDF{' '}
            <input
              type="file"
              accept="application/pdf"
              disabled={upload.isPending}
              onChange={(e) => {
                const f = e.target.files?.[0]
                if (f) upload.mutate(f)
              }}
            />
            {upload.isPending && ` ${progress}%`}
          </label>
        )}
      </div>
      {v.can_upload && (
        <div className="space-y-2 rounded border p-3">
          <h2 className="font-medium">New lecture</h2>
          {!v.syllabus_version_id && <p className="text-sm text-muted-foreground">Lock the syllabus first.</p>}
          <Input placeholder="Topic, e.g. Stack operations" value={topic} onChange={(e) => setTopic(e.target.value)} />
          <select className="rounded border px-2 py-1 text-sm" value={unitId} onChange={(e) => setUnitId(e.target.value)}>
            <option value="">Any unit</option>
            {v.units.map((u) => (
              <option key={u.id} value={u.id}>
                Unit {u.number}: {u.title}
              </option>
            ))}
          </select>{' '}
          <Button disabled={!v.can_generate || topic.trim().length < 3 || generate.isPending} onClick={() => generate.mutate()}>
            Draft notes, slides and quiz
          </Button>
        </div>
      )}
      {[upload.error, generate.error, job.error].map((e, k) => (e ? <ErrorNotice key={k} error={e} /> : null))}
      {jobId && job.data && <JobStatus job={job.data} />}
      {created && (
        <Link className="text-sm underline" to={`/lecture-materials/${created}`}>
          Open the draft →
        </Link>
      )}
      <ul className="space-y-1 text-sm">
        {v.materials.map((m) => (
          <li key={m.id}>
            <Link className="underline" to={`/lecture-materials/${m.id}`}>
              v{m.version}: {m.topic}
            </Link>{' '}
            <Badge>{m.status}</Badge>
          </li>
        ))}
      </ul>
    </section>
  )
}

/** Review/edit one lecture material; the server re-runs the checks on every save. */
export function LectureMaterialPage() {
  const { materialId = '' } = useParams()
  const queryClient = useQueryClient()
  const key = ['lecture-material', materialId]
  const material = useQuery({ queryKey: key, queryFn: () => apiGet<Material>(`/lecture-materials/${materialId}`) })
  const [comment, setComment] = useState('')
  const save = useMutation({
    mutationFn: (content: Content) => apiSend<Material>('PUT', `/lecture-materials/${materialId}`, { content }),
    onSuccess: (m) => queryClient.setQueryData(key, m),
  })
  const act = useMutation({
    mutationFn: (action: string) => apiSend<Material>('POST', `/lecture-materials/${materialId}/${action}`, { comment: comment || null }),
    onSuccess: (m) => queryClient.setQueryData(key, m),
  })
  if (material.error) return <ErrorNotice error={material.error} />
  if (!material.data) return <p className="text-sm text-muted-foreground">Loading…</p>
  const m = material.data
  const edit = (change: (c: Content) => void) => {
    const next: Content = structuredClone(m.content)
    change(next)
    save.mutate(next)
  }
  const issuesAt = (path: string) => m.report.issues.filter((i) => i.path === path)
  return (
    <section className="max-w-4xl space-y-5">
      <div className="space-y-1">
        <Link to={`/offerings/${m.offering_id}/materials`} className="text-sm underline">
          ← Lecture material
        </Link>
        <h1 className="text-xl font-semibold">
          {m.topic}, version {m.version} <Badge>{m.status}</Badge>
        </h1>
        {m.form_link && (
          <a className="text-sm underline" href={m.form_link} target="_blank" rel="noopener noreferrer">
            Quiz form
          </a>
        )}
      </div>
      {m.report.issues
        .filter((i) => !i.path)
        .map((i, k) => (
          <p key={k} className={i.severity === 'error' ? 'text-sm text-red-700' : 'text-sm text-amber-700'}>
            {i.message}
          </p>
        ))}
      {m.report.passed && <Badge variant="success">Checks pass</Badge>}
      <h2 className="font-medium">Notes</h2>
      {m.content.notes.map((n, i) => (
        <div key={i} className="space-y-1 rounded border p-2 text-sm">
          <p className="font-medium">
            {n.heading} <span className="text-muted-foreground">[{n.cites.join(', ')}]</span>
          </p>
          {m.can_edit ? (
            <textarea
              className="h-28 w-full rounded border p-1"
              defaultValue={n.body}
              onBlur={(e) => e.target.value !== n.body && edit((c) => (c.notes[i].body = e.target.value))}
            />
          ) : (
            <p className="whitespace-pre-wrap">{n.body}</p>
          )}
          {issuesAt(`notes[${i}]`).map((x, k) => (
            <p key={k} className="text-red-700">
              {x.message}
            </p>
          ))}
        </div>
      ))}
      <h2 className="font-medium">Slide outline</h2>
      <ol className="list-decimal space-y-1 pl-5 text-sm">
        {m.content.slides.map((s, i) => (
          <li key={i}>
            {s.title}
            <ul className="list-disc pl-5">
              {s.bullets.map((b, k) => (
                <li key={k}>{b}</li>
              ))}
            </ul>
          </li>
        ))}
      </ol>
      <h2 className="font-medium">Quiz</h2>
      {m.content.quiz.map((q, i) => (
        <div key={i} className="space-y-1 rounded border p-2 text-sm">
          {m.can_edit ? (
            <Input
              defaultValue={q.question}
              onBlur={(e) => e.target.value !== q.question && edit((c) => (c.quiz[i].question = e.target.value))}
            />
          ) : (
            <p>
              {i + 1}. {q.question}
            </p>
          )}
          {m.can_edit ? (
            <div className="space-y-1 pl-2" role="radiogroup" aria-label={`Correct answer for question ${i + 1}`}>
              {q.options.map((o, k) => (
                <label key={`${m.version}-${i}-${k}-${o}`} className="flex items-center gap-2">
                  <input
                    type="radio"
                    name={`answer-${i}`}
                    checked={k === q.answer_index}
                    aria-label={`Option ${String.fromCharCode(65 + k)} is correct`}
                    onChange={() => edit((c) => (c.quiz[i].answer_index = k))}
                  />
                  <span className="w-4">{String.fromCharCode(65 + k)}.</span>
                  <Input
                    defaultValue={o}
                    aria-label={`Option ${String.fromCharCode(65 + k)}`}
                    onBlur={(e) => e.target.value !== o && edit((c) => (c.quiz[i].options[k] = e.target.value))}
                  />
                </label>
              ))}
              <p className="text-xs text-muted-foreground">
                Tick the correct option. The answer must appear in the cited passage ({q.cites.join(', ')}); the checks re-run on save.
              </p>
            </div>
          ) : (
            <ol className="list-[upper-alpha] pl-6">
              {q.options.map((o, k) => (
                <li key={k} className={k === q.answer_index ? 'font-medium' : ''}>
                  {o}
                </li>
              ))}
            </ol>
          )}
          <p className="text-muted-foreground">
            {q.explanation} [{q.cites.join(', ')}]
          </p>
          {issuesAt(`quiz[${i}]`).map((x, k) => (
            <p key={k} className="text-red-700">
              {x.message}
            </p>
          ))}
        </div>
      ))}
      <h2 className="font-medium">Sources</h2>
      <ul className="space-y-1 text-sm">
        {m.sources.map((s) => (
          <li key={s.key}>
            <span className="font-medium">{s.key}</span> {s.source_title}
            {s.page != null && `, page ${s.page}`}: <span className="text-muted-foreground">{s.excerpt}…</span>
          </li>
        ))}
      </ul>
      {[save.error, act.error].map((e, k) => (e ? <ErrorNotice key={k} error={e} /> : null))}
      <div className="flex flex-wrap items-center gap-2">
        {(m.can_review || m.can_submit) && (
          <Input placeholder="Comment" value={comment} onChange={(e) => setComment(e.target.value)} className="max-w-sm" />
        )}
        {m.can_submit && <Button onClick={() => act.mutate('submit')}>Submit to HoD</Button>}
        {m.can_review && <Button onClick={() => act.mutate('approve')}>Approve</Button>}
        {m.can_review && (
          <Button variant="outline" disabled={!comment.trim()} onClick={() => act.mutate('request-changes')}>
            Request changes
          </Button>
        )}
        {m.can_release && <Button onClick={() => act.mutate('release')}>Release</Button>}
      </div>
      {(m.status === 'approved' || m.status === 'released') && <OutputsPanel entityType="lecture_material" entityId={m.id} />}
    </section>
  )
}
