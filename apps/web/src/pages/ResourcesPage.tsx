import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router'

import { ErrorNotice } from '@/components/ErrorNotice'
import { JobStatus } from '@/components/JobStatus'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { apiGet, apiSend } from '@/lib/api'
import { FINISHED, useJob } from '@/lib/syllabus'

type Item = {
  id: string
  unit_id: string | null
  unit_index: number | null
  source: string
  url: string
  type: string
  title: string
  confirmed_title: string | null
  author: string | null
  duration_s: number | null
  co_codes: string[]
  link_status: string
  link_reason: string | null
  ai_score: number | null
  ai_reason: string | null
  added_by: string
  removed: boolean
}
type Issue = { code: string; severity: string; message: string; unit: number | null }
type ResourceList = {
  id: string
  version: number
  status: string
  syllabus_version_id: string
  offering_id: string
  units: { index: number; id: string; number: number; title: string }[]
  items: Item[]
  report: { passed: boolean; issues: Issue[] }
  unranked_units: number[]
  source_warnings: string[]
  sheet_link: string | null
  drafted_by: { model: string; calls: number }[]
  can_edit: boolean
  can_submit: boolean
  can_review: boolean
  can_release: boolean
  approvals: { to_state: string; comment: string | null; created_at: string; actor_name: string | null }[]
}
type View = {
  syllabus_version_id: string
  offering_id: string
  current: ResourceList | null
  can_generate: boolean
  active_job_id?: string | null
}

const LINK_BADGE: Record<string, 'success' | 'warning' | 'error' | 'default'> = {
  ok: 'success',
  unchecked: 'default',
  unreachable: 'warning',
  robots_disallowed: 'warning',
  broken: 'error',
  blocked: 'error',
  gone: 'error',
}

function safeHref(url: string): string | undefined {
  return /^https?:\/\//i.test(url) ? url : undefined
}

function UnitBlock({ list, unitIndex, onEdit, onAdd, busy }: {
  list: ResourceList
  unitIndex: number
  onEdit: (id: string, patch: Partial<Item>) => void
  onAdd: (unitId: string, url: string, type: string, title: string) => void
  busy: boolean
}) {
  const unit = list.units[unitIndex]
  const items = list.items.filter((i) => i.unit_index === unitIndex)
  const [url, setUrl] = useState('')
  const [title, setTitle] = useState('')
  const [type, setType] = useState('') // no default: faculty pick the type
  const issues = list.report.issues.filter((i) => i.unit === unitIndex)
  return (
    <div className="space-y-2 rounded-md border border-border p-3">
      <h2 className="font-medium">
        Unit {unit.number}: {unit.title}{' '}
        {list.unranked_units.includes(unitIndex) && <Badge variant="warning">not ranked (AI unavailable): pick by hand</Badge>}
      </h2>
      {issues.map((i, k) => (
        <p key={k} className="text-xs text-red-700">✕ {i.message}</p>
      ))}
      <table className="w-full text-sm">
        <tbody>
          {items.map((i) => (
            <tr key={i.id} className={`border-t border-border align-top ${i.removed ? 'opacity-60' : ''}`}>
              <td className="py-1 pr-2">
                <input
                  type="checkbox"
                  aria-label="Include"
                  checked={!i.removed}
                  disabled={!list.can_edit || busy}
                  onChange={(e) => onEdit(i.id, { removed: !e.target.checked })}
                />
              </td>
              <td className="pr-2">
                {list.can_edit ? (
                  <Input
                    defaultValue={i.title}
                    aria-label="Title"
                    onBlur={(e) => e.target.value !== i.title && onEdit(i.id, { confirmed_title: e.target.value })}
                  />
                ) : (
                  <span>{i.title}</span>
                )}
                <div className="text-xs text-muted-foreground">
                  {i.type} · {i.source}
                  {i.duration_s ? ` · ${Math.round(i.duration_s / 60)} min` : ''}
                  {i.co_codes.length ? ` · ${i.co_codes.join(', ')}` : ''}
                  {i.ai_score !== null ? ` · score ${i.ai_score.toFixed(2)}` : ''}
                </div>
                {i.ai_reason && <div className="text-xs text-muted-foreground">AI: {i.ai_reason}</div>}
              </td>
              <td className="pr-2 whitespace-nowrap">
                <Badge variant={LINK_BADGE[i.link_status] ?? 'default'}>{i.link_status}</Badge>
              </td>
              <td className="whitespace-nowrap">
                {safeHref(i.url) && (
                  <a className="underline" href={safeHref(i.url)} target="_blank" rel="noopener noreferrer nofollow">
                    open
                  </a>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {list.can_edit && (
        <form
          className="flex flex-wrap gap-2"
          onSubmit={(e) => {
            e.preventDefault()
            onAdd(unit.id, url, type, title)
            setUrl('')
            setTitle('')
            setType('')
          }}
        >
          <Input className="w-64" placeholder="https://…" value={url} onChange={(e) => setUrl(e.target.value)} aria-label="URL" />
          <Input className="w-56" placeholder="Title" value={title} onChange={(e) => setTitle(e.target.value)} aria-label="New title" />
          <select className="rounded-md border border-border px-2 text-sm" value={type} onChange={(e) => setType(e.target.value)} aria-label="Type" required>
            <option value="" disabled>
              Type…
            </option>
            {['video', 'book', 'notes', 'article', 'paper', 'course'].map((t) => (
              <option key={t}>{t}</option>
            ))}
          </select>
          <Button size="sm" variant="outline" disabled={busy || !url || !title || !type}>
            Add (link is checked)
          </Button>
        </form>
      )}
    </div>
  )
}

/** Free learning resources per unit: AI ranks found resources, faculty choose, HoD approves. */
export function ResourcesPage() {
  const { versionId = '', listId = '' } = useParams()
  const queryClient = useQueryClient()
  const [jobId, setJobId] = useState<string | null>(null)
  const [comment, setComment] = useState('')
  const view = useQuery({
    queryKey: ['resources', versionId, listId],
    queryFn: async (): Promise<View> => {
      if (versionId) return apiGet<View>(`/syllabus-versions/${versionId}/resources`)
      const l = await apiGet<ResourceList>(`/resource-lists/${listId}`)
      return { syllabus_version_id: l.syllabus_version_id, offering_id: l.offering_id, current: l, can_generate: false }
    },
  })
  const refresh = () => void queryClient.invalidateQueries({ queryKey: ['resources'] })
  // a search or re-check still running after a reload is picked up from the server
  const shownJobId = jobId ?? view.data?.active_job_id ?? null
  const job = useJob(shownJobId)
  const finished = job.data && FINISHED.includes(job.data.status)
  useEffect(() => {
    if (finished) refresh()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [finished])

  const list = view.data?.current
  const lastChangeRequest = [...(list?.approvals ?? [])].reverse().find((a) => a.to_state === 'changes_requested')
  const generate = useMutation({
    mutationFn: () => apiSend<{ job_id: string }>('POST', `/syllabus-versions/${versionId}/resources/generate`),
    onSuccess: (r) => setJobId(r.job_id),
  })
  const edit = useMutation({
    mutationFn: (patch: { id: string } & Partial<Item>) =>
      apiSend<ResourceList>('PUT', `/resource-lists/${list?.id}/items`, { items: [patch] }),
    onSuccess: refresh,
  })
  const add = useMutation({
    mutationFn: (b: { unit_id: string; url: string; type: string; title: string }) =>
      apiSend<{ job_id: string }>('POST', `/resource-lists/${list?.id}/items`, b),
    onSuccess: (r) => setJobId(r.job_id),
  })
  const recheck = useMutation({
    mutationFn: () => apiSend<{ job_id: string }>('POST', `/resource-lists/${list?.id}/recheck`),
    onSuccess: (r) => setJobId(r.job_id),
  })
  const act = useMutation({
    mutationFn: (action: string) => apiSend<ResourceList>('POST', `/resource-lists/${list?.id}/${action}`, { comment: comment || null }),
    onSuccess: () => {
      setComment('')
      refresh()
    },
  })

  if (view.error) return <ErrorNotice error={view.error} />
  if (!view.data) return <p className="text-sm text-muted-foreground">Loading…</p>
  const busy = edit.isPending || add.isPending

  return (
    <section className="max-w-5xl space-y-4">
      <div className="space-y-1">
        <Link to={`/offerings/${view.data.offering_id}`} className="text-sm underline">
          ← Offering
        </Link>
        <h1 className="text-xl font-semibold">Learning resources {list ? `· version ${list.version}` : ''}</h1>
        <p className="text-sm text-muted-foreground">
          Free resources found for each unit. Every link was checked before it is shown. Tick the ones to keep.
        </p>
      </div>
      {list?.status === 'changes_requested' && lastChangeRequest && (
        <div role="status" className="rounded border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900">
          <p className="font-medium">
            Changes requested{lastChangeRequest.actor_name ? ` by ${lastChangeRequest.actor_name}` : ''}
          </p>
          {lastChangeRequest.comment && <p className="whitespace-pre-wrap">{lastChangeRequest.comment}</p>}
        </div>
      )}
      {[generate.error, edit.error, add.error, recheck.error, act.error, job.error].map((e, k) => (e ? <ErrorNotice key={k} error={e} /> : null))}
      {shownJobId && job.data && <JobStatus job={job.data} />}
      {view.data.can_generate && (
        <Button size="sm" onClick={() => generate.mutate()} disabled={generate.isPending}>
          Find resources
        </Button>
      )}
      {list && (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant={list.status === 'approved' || list.status === 'released' ? 'success' : 'default'}>{list.status.replace('_', ' ')}</Badge>
            {list.report.passed ? <Badge variant="success">rules pass</Badge> : <Badge variant="warning">rules not met</Badge>}
            {list.drafted_by.map((d) => (
              <span key={d.model} className="text-xs text-muted-foreground">
                ranked by {d.model} ({d.calls} calls)
              </span>
            ))}
            {list.sheet_link && safeHref(list.sheet_link) && (
              <a className="text-sm underline" href={safeHref(list.sheet_link)} target="_blank" rel="noopener noreferrer">
                Sheet
              </a>
            )}
            <span className="ml-auto flex gap-2">
              {list.can_edit && (
                <Button size="sm" variant="outline" onClick={() => recheck.mutate()} disabled={recheck.isPending}>
                  Re-check links
                </Button>
              )}
              {list.can_edit && (
                <Button size="sm" onClick={() => act.mutate('submit')} disabled={!list.can_submit || act.isPending}>
                  Submit for approval
                </Button>
              )}
            </span>
          </div>
          {list.source_warnings.length > 0 && (
            <p className="text-xs text-amber-800">Some sources were unavailable: {list.source_warnings.join('; ')}</p>
          )}
          {(list.can_review || list.can_release) && (
            <div className="space-y-2 rounded-md border border-border p-3">
              <textarea
                className="w-full rounded-md border border-border p-2 text-sm"
                rows={2}
                placeholder="Comment (required to request changes)"
                value={comment}
                onChange={(e) => setComment(e.target.value)}
              />
              <div className="flex gap-2">
                {list.can_review && (
                  <>
                    <Button size="sm" onClick={() => act.mutate('approve')} disabled={act.isPending}>
                      Approve
                    </Button>
                    <Button size="sm" variant="outline" onClick={() => act.mutate('request-changes')} disabled={act.isPending || !comment.trim()}>
                      Request changes
                    </Button>
                  </>
                )}
                {list.can_release && (
                  <Button size="sm" onClick={() => act.mutate('release')} disabled={act.isPending}>
                    Release (Sheet + email)
                  </Button>
                )}
              </div>
            </div>
          )}
          {list.units.map((u) => (
            <UnitBlock
              key={u.id}
              list={list}
              unitIndex={u.index}
              busy={busy}
              onEdit={(id, patch) => edit.mutate({ id, ...patch })}
              onAdd={(unitId, url, type, title) => add.mutate({ unit_id: unitId, url, type, title })}
            />
          ))}
        </>
      )}
      {list && list.approvals.length > 0 && (
        <div className="space-y-1 text-sm">
          <h2 className="font-medium">History</h2>
          <ul className="text-muted-foreground">
            {list.approvals.map((a, k) => (
              <li key={k}>
                {a.created_at.slice(0, 16).replace('T', ' ')}: {a.to_state.replace('_', ' ')}
                {a.actor_name ? ` by ${a.actor_name}` : ''}
                {a.comment ? ` — "${a.comment}"` : ''}
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  )
}
