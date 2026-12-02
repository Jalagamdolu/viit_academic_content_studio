import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link, useParams } from 'react-router'

import { ErrorNotice } from '@/components/ErrorNotice'
import { OutputsPanel } from '@/components/OutputsPanel'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { apiSend } from '@/lib/api'
import { type Completeness, type CourseFile, type CourseFileView, type SectionState, useCourseFile } from '@/lib/outputs'

const STATE_BADGE: Record<SectionState, 'success' | 'warning' | 'error'> = {
  done: 'success',
  pending: 'warning',
  missing: 'error',
}

/** Where to go to fix a section (the checklist's fix links). */
function fixLink(key: string, view: CourseFileView): string | null {
  const o = view.offering_id
  const sv = view.links.syllabus_version_id
  switch (key) {
    case 'syllabus':
    case 'course_outcomes':
      return sv ? `/syllabus/${sv}` : `/offerings/${o}`
    case 'co_po':
      return sv ? `/syllabus/${sv}/co-po` : `/offerings/${o}`
    case 'lesson_plan':
      return view.links.lesson_plan_id ? `/lesson-plans/${view.links.lesson_plan_id}` : `/offerings/${o}/lesson-plans`
    default:
      return null // course info, timetable: set by the admin/HoD; later modules: not built yet
  }
}

export function Checklist({ report, view }: { report: Completeness; view: CourseFileView }) {
  return (
    <ul className="space-y-1 text-sm">
      {report.sections.map((s) => {
        const link = s.state !== 'done' ? fixLink(s.key, view) : null
        return (
          <li key={s.key} className="flex flex-wrap items-center gap-2">
            <Badge variant={STATE_BADGE[s.state]}>{s.state}</Badge>
            <span className="font-medium">{s.title}</span>
            {!s.required && s.state !== 'done' && <span className="text-xs text-muted-foreground">(not required yet)</span>}
            <span className="text-muted-foreground">{s.reason}</span>
            {link && (
              <Link className="underline" to={link}>
                fix
              </Link>
            )}
          </li>
        )
      })}
    </ul>
  )
}

/** Course file for one offering: checklist, submit, HoD approve/release, documents. */
export function CourseFilePage() {
  const { offeringId = '' } = useParams()
  const queryClient = useQueryClient()
  const view = useCourseFile(offeringId)
  const [comment, setComment] = useState('')
  const refresh = () => queryClient.invalidateQueries({ queryKey: ['course-file', offeringId] })

  const create = useMutation({
    mutationFn: () => apiSend<CourseFile>('POST', `/offerings/${offeringId}/course-files`),
    onSuccess: refresh,
  })
  const act = useMutation({
    mutationFn: ({ id, action }: { id: string; action: string }) =>
      apiSend<CourseFile>('POST', `/course-files/${id}/${action}`, action === 'refresh' ? undefined : { comment: comment || null }),
    onSuccess: () => {
      setComment('')
      void refresh()
    },
  })

  if (view.error) return <ErrorNotice error={view.error} />
  if (!view.data) return <p className="text-sm text-muted-foreground">Loading…</p>
  const v = view.data
  const cf = v.current

  return (
    <section className="max-w-4xl space-y-5">
      <div className="space-y-1">
        <Link to={`/offerings/${offeringId}`} className="text-sm underline">
          ← Offering
        </Link>
        <h1 className="text-xl font-semibold">
          Course file · {v.course_code} {v.course_title} · {v.academic_year} · Section {v.section}
        </h1>
      </div>
      {[create.error, act.error].map((e, k) => (e ? <ErrorNotice key={k} error={e} /> : null))}

      {v.live ? (
        <div className="space-y-2 rounded-md border border-border p-3">
          <h2 className="font-medium">
            Checklist (now){' '}
            {v.live.complete ? <Badge variant="success">ready</Badge> : <Badge variant="warning">not ready</Badge>}
          </h2>
          <Checklist report={v.live} view={v} />
          {v.can_create && (
            <Button size="sm" onClick={() => create.mutate()} disabled={create.isPending}>
              {cf ? 'Start a new version' : 'Create course file'}
            </Button>
          )}
        </div>
      ) : (
        <p className="text-sm text-muted-foreground">Read-only: the latest approved or released version.</p>
      )}

      {cf && (
        <div className="space-y-3 rounded-md border border-border p-3">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="font-medium">Version {cf.version}</h2>
            <Badge variant={cf.status === 'approved' || cf.status === 'released' ? 'success' : cf.status === 'changes_requested' ? 'warning' : 'default'}>
              {cf.status.replace('_', ' ')}
            </Badge>
            <span className="ml-auto flex gap-2">
              {cf.can_refresh && (
                <Button size="sm" variant="outline" disabled={act.isPending} onClick={() => act.mutate({ id: cf.id, action: 'refresh' })}>
                  Refresh from approved parts
                </Button>
              )}
              {cf.can_submit && (
                <Button size="sm" disabled={act.isPending || !v.live?.complete} onClick={() => act.mutate({ id: cf.id, action: 'submit' })}>
                  Submit for approval
                </Button>
              )}
            </span>
          </div>
          {cf.checklist && (
            <details>
              <summary className="cursor-pointer text-sm">Checklist stored with this version</summary>
              <Checklist report={cf.checklist} view={v} />
            </details>
          )}
          {(cf.can_review || cf.can_release) && (
            <div className="space-y-2">
              <textarea
                className="w-full rounded-md border border-border p-2 text-sm"
                rows={2}
                placeholder="Comment (required to request changes)"
                value={comment}
                onChange={(e) => setComment(e.target.value)}
              />
              <div className="flex gap-2">
                {cf.can_review && (
                  <>
                    <Button size="sm" disabled={act.isPending} onClick={() => act.mutate({ id: cf.id, action: 'approve' })}>
                      Approve
                    </Button>
                    <Button size="sm" variant="outline" disabled={act.isPending || !comment.trim()} onClick={() => act.mutate({ id: cf.id, action: 'request-changes' })}>
                      Request changes
                    </Button>
                  </>
                )}
                {cf.can_release && (
                  <Button size="sm" disabled={act.isPending} onClick={() => act.mutate({ id: cf.id, action: 'release' })}>
                    Release (deliver to Drive)
                  </Button>
                )}
              </div>
            </div>
          )}
          {cf.approvals.length > 0 && (
            <ul className="text-xs text-muted-foreground">
              {cf.approvals.map((a, k) => (
                <li key={k}>
                  {new Date(a.created_at).toLocaleString()}: {a.to_state.replace('_', ' ')} by {a.actor_name}
                  {a.comment ? `: ${a.comment}` : ''}
                </li>
              ))}
            </ul>
          )}
          {(cf.status === 'approved' || cf.status === 'released') && <OutputsPanel entityType="course_file" entityId={cf.id} />}
        </div>
      )}
    </section>
  )
}
