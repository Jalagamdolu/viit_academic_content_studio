import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router'

import { ErrorNotice } from '@/components/ErrorNotice'
import { JobStatus } from '@/components/JobStatus'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { apiSend } from '@/lib/api'
import { useReadiness } from '@/lib/module1'
import { FINISHED, useJob } from '@/lib/syllabus'

/** Generate a lesson plan (when the syllabus is locked and CO-PO confirmed) and list plans. */
export function LessonPlansPage() {
  const { offeringId = '' } = useParams()
  const queryClient = useQueryClient()
  const readiness = useReadiness(offeringId)
  const [jobId, setJobId] = useState<string | null>(null)
  const job = useJob(jobId)

  const finished = job.data && FINISHED.includes(job.data.status)
  useEffect(() => {
    if (finished) void queryClient.invalidateQueries({ queryKey: ['lesson-plans', offeringId] })
  }, [finished, offeringId, queryClient])

  const generate = useMutation({
    mutationFn: () =>
      apiSend<{ job_id: string }>('POST', `/offerings/${offeringId}/lesson-plans/generate`, {
        syllabus_version_id: readiness.data?.syllabus_version_id,
      }),
    onSuccess: (r) => setJobId(r.job_id),
  })

  if (readiness.error) return <ErrorNotice error={readiness.error} />
  if (!readiness.data) return <p className="text-sm text-muted-foreground">Loading…</p>
  const r = readiness.data
  const planId = job.data?.result.lesson_plan_id

  return (
    <section className="max-w-3xl space-y-5">
      <div className="space-y-1">
        <Link to={`/offerings/${offeringId}`} className="text-sm underline">
          ← Offering
        </Link>
        <h1 className="text-xl font-semibold">Lesson plans</h1>
      </div>
      <ul className="space-y-1 text-sm">
        <li>
          Syllabus: <Badge variant={r.syllabus_status === 'locked' ? 'success' : 'warning'}>{r.syllabus_status ?? 'none'}</Badge>
          {r.syllabus_version_id && (
            <Link className="ml-2 underline" to={`/syllabus/${r.syllabus_version_id}`}>
              open
            </Link>
          )}
        </li>
        <li>
          CO–PO matrix: <Badge variant={r.matrix_status === 'confirmed' ? 'success' : 'warning'}>{r.matrix_status}</Badge>
          {r.syllabus_status === 'locked' && r.syllabus_version_id && (
            <Link className="ml-2 underline" to={`/syllabus/${r.syllabus_version_id}/co-po`}>
              open
            </Link>
          )}
        </li>
      </ul>
      <div className="space-y-2">
        <Button onClick={() => generate.mutate()} disabled={!r.can_generate || generate.isPending || (job.data && !finished)}>
          Generate lesson plan
        </Button>
        {!r.can_generate && (
          <p className="text-xs text-muted-foreground">Available once the syllabus is locked and its CO–PO matrix is confirmed.</p>
        )}
      </div>
      {generate.error ? <ErrorNotice error={generate.error} /> : null}
      {job.data && <JobStatus job={job.data} />}
      {planId && (
        <Link className="text-sm underline" to={`/lesson-plans/${planId}`}>
          Open the generated plan
        </Link>
      )}
      <div className="space-y-2">
        <h2 className="font-medium">Plans</h2>
        {r.plans.length === 0 ? (
          <p className="text-sm text-muted-foreground">No plans yet.</p>
        ) : (
          <ul className="divide-y divide-border rounded-md border border-border text-sm">
            {r.plans.map((p) => (
              <li key={p.id} className="flex items-center justify-between px-4 py-2">
                <Link to={`/lesson-plans/${p.id}`} className="underline">
                  Version {p.version}
                </Link>
                <span className="flex gap-2">
                  <Badge variant={p.status === 'approved' ? 'success' : 'default'}>{p.status}</Badge>
                  <span className="text-muted-foreground">{p.sessions} sessions</span>
                  {p.errors > 0 && <Badge variant="error">{p.errors} errors</Badge>}
                </span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  )
}
