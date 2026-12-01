import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router'

import { ErrorNotice } from '@/components/ErrorNotice'
import { JobStatus } from '@/components/JobStatus'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { apiDownload, apiGet, apiSend } from '@/lib/api'
import { useReadiness } from '@/lib/module1'
import { FINISHED, useJob } from '@/lib/syllabus'

type Blueprint = { id: string; name: string; total_marks: number; duration_minutes: number; synthetic: boolean }
type PaperSummary = { id: string; version: number; status: string; synthetic: boolean; blueprint: string; created_at: string }
type PapersView = { offering_id: string; papers: PaperSummary[]; can_generate: boolean }
type Question = {
  id: string
  part: string
  slot: number
  text: string
  marks: number
  unit_number: number | null
  co_code: string | null
  bloom_level: string | null
  tagged_bloom: string | null
  tagged_co: string | null
}
type Issue = { code: string; severity: string; message: string; unit: number | null; path: string | null }
type Paper = {
  id: string
  offering_id: string
  version: number
  status: string
  synthetic: boolean
  blueprint: Blueprint & { parts: { name: string; count: number; marks_each: number; bloom_levels: string[] }[] }
  questions: Question[]
  report: { passed: boolean; issues: Issue[] }
  has_master: boolean
  downloads: number
  can_edit: boolean
  can_submit: boolean
  can_review: boolean
  can_release: boolean
  can_download: boolean
}

/** Generate (synthetic only on a free key) and list an offering's question papers. */
export function QuestionPapersPage() {
  const { offeringId = '' } = useParams()
  const queryClient = useQueryClient()
  const readiness = useReadiness(offeringId)
  const view = useQuery({
    queryKey: ['question-papers', offeringId],
    queryFn: () => apiGet<PapersView>(`/offerings/${offeringId}/question-papers`),
  })
  const blueprints = useQuery({
    queryKey: ['blueprints'],
    queryFn: () => apiGet<Blueprint[]>('/question-papers/blueprints'),
  })
  const [blueprintId, setBlueprintId] = useState('')
  const [jobId, setJobId] = useState<string | null>(null)
  const job = useJob(jobId)
  const finished = job.data && FINISHED.includes(job.data.status)
  useEffect(() => {
    if (finished) void queryClient.invalidateQueries({ queryKey: ['question-papers', offeringId] })
  }, [finished, offeringId, queryClient])

  const generate = useMutation({
    mutationFn: () =>
      apiSend<{ job_id: string }>('POST', `/offerings/${offeringId}/question-papers/generate`, {
        syllabus_version_id: readiness.data?.syllabus_version_id,
        blueprint_id: blueprintId || blueprints.data?.[0]?.id,
        synthetic: true,
      }),
    onSuccess: (r) => setJobId(r.job_id),
  })

  if (view.error) return <ErrorNotice error={view.error} />
  if (!view.data) return <p className="text-sm text-muted-foreground">Loading…</p>
  const paperId = job.data?.result.question_paper_id
  const locked = readiness.data?.syllabus_status === 'locked'

  return (
    <section className="max-w-3xl space-y-5">
      <div className="space-y-1">
        <Link to={`/offerings/${offeringId}`} className="text-sm underline">
          ← Offering
        </Link>
        <h1 className="text-xl font-semibold">Question papers</h1>
        <p className="text-sm text-muted-foreground">
          Confidential. Visible to you and your HoD only; never sent to Drive or email.
        </p>
      </div>
      {view.data.can_generate && (
        <div className="space-y-2 rounded border p-3">
          <label className="block text-sm">
            Blueprint{' '}
            <select className="rounded border px-2 py-1" value={blueprintId} onChange={(e) => setBlueprintId(e.target.value)}>
              {(blueprints.data ?? []).map((b) => (
                <option key={b.id} value={b.id}>
                  {b.name} ({b.total_marks} marks, {b.duration_minutes} min)
                </option>
              ))}
            </select>
          </label>
          {!locked && <p className="text-sm text-muted-foreground">Lock the syllabus first.</p>}
          <Button disabled={!locked || generate.isPending || !blueprints.data?.length} onClick={() => generate.mutate()}>
            Draft a synthetic paper
          </Button>
          {[generate.error, job.error].map((e, k) => (e ? <ErrorNotice key={k} error={e} /> : null))}
          {jobId && job.data && <JobStatus job={job.data} />}
          {paperId && (
            <Link className="text-sm underline" to={`/question-papers/${paperId}`}>
              Open the draft →
            </Link>
          )}
        </div>
      )}
      <ul className="space-y-1 text-sm">
        {view.data.papers.map((p) => (
          <li key={p.id}>
            <Link className="underline" to={`/question-papers/${p.id}`}>
              Version {p.version}
            </Link>{' '}
            <Badge>{p.status}</Badge> {p.synthetic && <Badge variant="warning">synthetic</Badge>} {p.blueprint}
          </li>
        ))}
        {view.data.papers.length === 0 && <li className="text-muted-foreground">No papers yet.</li>}
      </ul>
    </section>
  )
}

/** Review/edit one paper; the server re-runs the blueprint checks on every save. */
export function QuestionPaperPage() {
  const { paperId = '' } = useParams()
  const queryClient = useQueryClient()
  const key = ['question-paper', paperId]
  const paper = useQuery({
    queryKey: key,
    queryFn: () => apiGet<Paper>(`/question-papers/${paperId}`),
    // after approval the sealed PDF is rendered by the worker: check back until it is there
    refetchInterval: (q) => {
      const d = q.state.data
      return d && (d.status === 'approved' || d.status === 'released') && !d.has_master ? 3000 : false
    },
  })
  const [comment, setComment] = useState('')
  const set = (p: Paper) => queryClient.setQueryData(key, p)
  const edit = useMutation({
    mutationFn: (q: Partial<Question> & { id: string }) =>
      apiSend<Paper>('PUT', `/question-papers/${paperId}/questions`, { questions: [q] }),
    onSuccess: set,
  })
  const act = useMutation({
    mutationFn: (action: string) => apiSend<Paper>('POST', `/question-papers/${paperId}/${action}`, { comment: comment || null }),
    onSuccess: set,
  })
  const download = useMutation({
    mutationFn: () => apiDownload(`/question-papers/${paperId}/download`),
    onSuccess: (blob) => {
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `question-paper-v${paper.data?.version ?? ''}.pdf`
      a.click()
      URL.revokeObjectURL(url)
      void queryClient.invalidateQueries({ queryKey: key })
    },
  })

  if (paper.error) return <ErrorNotice error={paper.error} />
  if (!paper.data) return <p className="text-sm text-muted-foreground">Loading…</p>
  const p = paper.data
  return (
    <section className="max-w-4xl space-y-5">
      <div className="space-y-1">
        <Link to={`/offerings/${p.offering_id}/question-papers`} className="text-sm underline">
          ← Question papers
        </Link>
        <h1 className="text-xl font-semibold">
          {p.blueprint.name}, version {p.version} <Badge>{p.status}</Badge>{' '}
          {p.synthetic && <Badge variant="warning">synthetic</Badge>}
        </h1>
        <p className="text-sm text-muted-foreground">
          {p.blueprint.total_marks} marks, {p.blueprint.duration_minutes} minutes. Downloads so far: {p.downloads}.
        </p>
      </div>
      <div className="space-y-1">
        {p.report.issues.map((i, k) => (
          <p key={k} className={i.severity === 'error' ? 'text-sm text-red-700' : 'text-sm text-amber-700'}>
            {i.message}
          </p>
        ))}
        {p.report.passed && <Badge variant="success">Blueprint checks pass</Badge>}
      </div>
      {p.blueprint.parts.map((part) => (
        <div key={part.name} className="space-y-2">
          <h2 className="font-medium">
            {part.name}: {part.count} × {part.marks_each} marks ({part.bloom_levels.join('/')})
          </h2>
          {p.questions
            .filter((q) => q.part === part.name)
            .map((q) => (
              <div key={q.id} className="space-y-1 rounded border p-2 text-sm">
                {p.can_edit ? (
                  <textarea
                    className="w-full rounded border p-1"
                    defaultValue={q.text}
                    onBlur={(e) => e.target.value !== q.text && edit.mutate({ id: q.id, text: e.target.value })}
                  />
                ) : (
                  <p>
                    {p.questions.indexOf(q) + 1}. {q.text}
                  </p>
                )}
                <p className="text-muted-foreground">
                  Unit {q.unit_number ?? '?'} · {q.tagged_co ?? q.co_code ?? 'no CO'} · {q.tagged_bloom ?? q.bloom_level ?? '?'}
                  {q.tagged_bloom && q.bloom_level && q.tagged_bloom !== q.bloom_level && ` (drafted as ${q.bloom_level})`}
                </p>
              </div>
            ))}
        </div>
      ))}
      {[edit.error, act.error, download.error].map((e, k) => (e ? <ErrorNotice key={k} error={e} /> : null))}
      <div className="flex flex-wrap items-center gap-2">
        {(p.can_review || p.can_submit) && (
          <Input placeholder="Comment" value={comment} onChange={(e) => setComment(e.target.value)} className="max-w-sm" />
        )}
        {p.can_submit && <Button onClick={() => act.mutate('submit')}>Submit to HoD</Button>}
        {p.can_review && <Button onClick={() => act.mutate('approve')}>Approve</Button>}
        {p.can_review && (
          <Button variant="outline" disabled={!comment.trim()} onClick={() => act.mutate('request-changes')}>
            Request changes
          </Button>
        )}
        {p.can_release && <Button onClick={() => act.mutate('release')}>Release</Button>}
        {p.can_download && (
          <Button variant="outline" disabled={download.isPending} onClick={() => download.mutate()}>
            Download watermarked PDF
          </Button>
        )}
        {(p.status === 'approved' || p.status === 'released') && !p.has_master && (
          <span className="text-sm text-muted-foreground">Preparing the PDF…</span>
        )}
      </div>
    </section>
  )
}
