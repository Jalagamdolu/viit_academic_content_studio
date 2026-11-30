import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link, useParams } from 'react-router'

import { ErrorNotice } from '@/components/ErrorNotice'
import { OutputsPanel } from '@/components/OutputsPanel'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input, Textarea } from '@/components/ui/input'
import { apiSend } from '@/lib/api'
import { sessionIssues, usePlan, WEEKDAYS, type LessonPlan, type Session } from '@/lib/module1'

type Edit = Pick<Session, 'objective' | 'method' | 'activity' | 'co_codes' | 'references'>

function Summary({ plan }: { plan: LessonPlan }) {
  const a = plan.allocation
  if (!a) return null
  return (
    <div className="grid gap-2 rounded-md border border-border p-3 text-sm sm:grid-cols-3">
      <div>
        <div className="text-muted-foreground">Teaching window</div>
        <div>
          {a.first_date} → {a.last_date}
        </div>
      </div>
      <div>
        <div className="text-muted-foreground">Theory slots available</div>
        <div>
          {a.slots_available} (+{a.lab_slots} lab slots, not allocated)
        </div>
      </div>
      <div>
        <div className="text-muted-foreground">Hours planned in the syllabus</div>
        <div>{a.hours_planned}</div>
      </div>
      <div>
        <div className="text-muted-foreground">Teaching / buffer sessions</div>
        <div>
          {a.teaching_sessions} / {a.buffer_sessions}
        </div>
      </div>
      <div className="sm:col-span-2">
        <div className="text-muted-foreground">Balance</div>
        <div>
          {a.shortfall_hours > 0 ? (
            <Badge variant="warning">{a.shortfall_hours} hours short</Badge>
          ) : a.surplus_slots > 0 ? (
            <Badge variant="default">{a.surplus_slots} extra slots used for revision</Badge>
          ) : (
            <Badge variant="success">exact fit</Badge>
          )}
        </div>
      </div>
    </div>
  )
}

/** Session table grouped by unit. Dates and topics are fixed by the allocation; content is editable. */
export function LessonPlanPage() {
  const { planId = '' } = useParams()
  const queryClient = useQueryClient()
  const plan = usePlan(planId)
  const [edits, setEdits] = useState<Record<number, Edit>>({})
  const [comment, setComment] = useState('')

  const onSaved = (p: LessonPlan) => {
    setEdits({})
    queryClient.setQueryData(['lesson-plan', planId], p)
  }
  const save = useMutation({
    mutationFn: () =>
      apiSend<LessonPlan>('PUT', `/lesson-plans/${planId}/sessions`, {
        sessions: Object.entries(edits).map(([no, e]) => ({ session_no: Number(no), ...e })),
      }),
    onSuccess: onSaved,
  })
  const act = useMutation({
    mutationFn: (action: 'submit' | 'approve' | 'request-changes' | 'release') =>
      apiSend<LessonPlan>('POST', `/lesson-plans/${planId}/${action}`, { comment: comment || null }),
    onSuccess: (p) => {
      setComment('')
      onSaved(p)
    },
  })

  if (plan.error) return <ErrorNotice error={plan.error} />
  if (!plan.data) return <p className="text-sm text-muted-foreground">Loading…</p>
  const p = plan.data
  const dirty = Object.keys(edits).length > 0
  const value = (s: Session): Edit =>
    edits[s.session_no] ?? { objective: s.objective, method: s.method, activity: s.activity, co_codes: s.co_codes, references: s.references }
  const change = (s: Session, patch: Partial<Edit>) => setEdits((prev) => ({ ...prev, [s.session_no]: { ...value(s), ...patch } }))
  const units = [...new Set(p.sessions.map((s) => s.unit_index))]
  const errors = p.validation_report?.issues.filter((i) => i.severity === 'error') ?? []
  const planLevel = (p.validation_report?.issues ?? []).filter((i) => !i.path.startsWith('sessions['))

  return (
    <section className="space-y-4">
      <div className="space-y-1">
        <Link to={`/offerings/${p.offering_id}/lesson-plans`} className="text-sm underline">
          ← Lesson plans
        </Link>
        <h1 className="text-xl font-semibold">Lesson plan, version {p.version}</h1>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Badge variant={p.status === 'approved' ? 'success' : p.status === 'changes_requested' ? 'warning' : 'default'}>{p.status}</Badge>
        {p.validation_report && (p.validation_report.passed ? <Badge variant="success">Checks pass</Badge> : <Badge variant="error">{errors.length} to fix</Badge>)}
        {dirty && <Badge variant="warning">Unsaved changes</Badge>}
        <span className="ml-auto flex gap-2">
          {p.can_edit && (
            <Button size="sm" variant="outline" onClick={() => save.mutate()} disabled={!dirty || save.isPending}>
              Save changes
            </Button>
          )}
          {p.can_edit && (
            <Button size="sm" onClick={() => act.mutate('submit')} disabled={dirty || !p.can_submit || act.isPending}>
              Submit for approval
            </Button>
          )}
        </span>
      </div>
      {[save.error, act.error].map((e, k) => (e ? <ErrorNotice key={k} error={e} /> : null))}
      <Summary plan={p} />
      <p className="text-xs text-muted-foreground">
        AI draft:{' '}
        {p.drafted_by.length === 0
          ? 'no AI calls recorded'
          : p.drafted_by.map((d) => `drafted by ${d.model} (${d.calls} ${d.calls === 1 ? 'call' : 'calls'})`).join('; ')}
      </p>
      {[...p.allocation_issues, ...planLevel].map((i, k) => (
        <p key={k} className={`text-xs ${i.severity === 'error' ? 'text-red-700' : 'text-amber-800'}`}>
          {i.severity === 'error' ? '✕ ' : '! '}
          {i.message}
        </p>
      ))}

      {p.can_review && (
        <div className="space-y-2 rounded-md border border-border p-3">
          <h2 className="font-medium">Review</h2>
          <Textarea rows={2} placeholder="Comment (required to request changes)" value={comment} onChange={(e) => setComment(e.target.value)} />
          <div className="flex gap-2">
            <Button size="sm" onClick={() => act.mutate('approve')} disabled={act.isPending}>
              Approve
            </Button>
            <Button size="sm" variant="outline" onClick={() => act.mutate('request-changes')} disabled={act.isPending || !comment.trim()}>
              Request changes
            </Button>
          </div>
        </div>
      )}

      {p.can_release && (
        <div className="flex items-center gap-2 rounded-md border border-border p-3">
          <span className="text-sm">Approved. Releasing delivers the Word and PDF files to Drive and emails a link.</span>
          <Button size="sm" className="ml-auto" onClick={() => act.mutate('release')} disabled={act.isPending}>
            Release
          </Button>
        </div>
      )}
      {(p.status === 'approved' || p.status === 'released') && <OutputsPanel entityType="lesson_plan" entityId={p.id} />}

      {units.map((ui) => {
        const rows = p.sessions.filter((s) => s.unit_index === ui)
        return (
          <div key={ui} className="space-y-1">
            <h2 className="font-medium">
              Unit {ui + 1}: {rows[0]?.unit_title}{' '}
              <span className="text-sm font-normal text-muted-foreground">({rows.length} sessions)</span>
            </h2>
            <div className="overflow-x-auto">
              <table className="w-full min-w-[900px] text-sm">
                <thead>
                  <tr className="text-left text-xs text-muted-foreground">
                    <th className="w-10 font-normal">#</th>
                    <th className="w-28 font-normal">Date</th>
                    <th className="w-48 font-normal">Topic</th>
                    <th className="font-normal">Objective</th>
                    <th className="w-36 font-normal">Method</th>
                    <th className="w-24 font-normal">COs</th>
                    <th className="font-normal">Activity</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((s) => {
                    const v = value(s)
                    const issues = sessionIssues(p.validation_report, s.session_no)
                    return (
                      <tr key={s.id} className="border-t border-border align-top">
                        <td className="py-1 text-xs text-muted-foreground">{s.session_no}</td>
                        <td className="py-1 text-xs">
                          {WEEKDAYS[s.weekday]} {s.date}
                          <div className="text-muted-foreground">P{s.start_period}</div>
                        </td>
                        <td className="py-1 pr-2 text-xs">{s.is_buffer ? <Badge>revision</Badge> : s.topic_titles.join('; ')}</td>
                        <td className="py-1 pr-2">
                          <Textarea rows={2} aria-label={`Objective ${s.session_no}`} value={v.objective ?? ''} disabled={!p.can_edit} onChange={(e) => change(s, { objective: e.target.value })} />
                          {issues.map((i, k) => (
                            <p key={k} className="text-xs text-red-700">
                              ✕ {i.message}
                            </p>
                          ))}
                        </td>
                        <td className="py-1 pr-2">
                          <select
                            aria-label={`Method ${s.session_no}`}
                            className="w-full rounded-md border border-border px-1 py-1"
                            value={v.method ?? ''}
                            disabled={!p.can_edit}
                            onChange={(e) => change(s, { method: e.target.value })}
                          >
                            <option value="">–</option>
                            {[...new Set([...p.methods, ...(v.method ? [v.method] : [])])].map((m) => (
                              <option key={m} value={m}>
                                {m}
                              </option>
                            ))}
                          </select>
                        </td>
                        <td className="py-1 pr-2">
                          <Input
                            aria-label={`COs ${s.session_no}`}
                            value={v.co_codes.join(', ')}
                            disabled={!p.can_edit}
                            onChange={(e) => change(s, { co_codes: e.target.value.split(',').map((c) => c.trim()).filter(Boolean) })}
                          />
                        </td>
                        <td className="py-1">
                          <Textarea rows={2} aria-label={`Activity ${s.session_no}`} value={v.activity ?? ''} disabled={!p.can_edit} onChange={(e) => change(s, { activity: e.target.value })} />
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          </div>
        )
      })}

      {p.approvals.length > 0 && (
        <div className="space-y-1 text-sm">
          <h2 className="font-medium">History</h2>
          <ul className="text-muted-foreground">
            {p.approvals.map((a, k) => (
              <li key={k}>
                {a.created_at.slice(0, 16).replace('T', ' ')}: {a.from_state} → {a.to_state}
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
