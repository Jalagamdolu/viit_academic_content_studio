import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { ErrorNotice } from '@/components/ErrorNotice'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { apiGet, apiSend } from '@/lib/api'

export type ResumableJob = {
  execution_id: string
  graph: string
  status: string
  error_code: string | null
  ended_at: string | null
  course_code: string | null
  section: string | null
  requested_by_name: string | null
  queue_status: string | null
}

const REASONS: Record<string, string> = {
  LLM_QUOTA_EXHAUSTED: 'AI quota used up for the day',
  LLM_UNAVAILABLE: 'AI service unavailable',
}

/** Admin: jobs the AI service stopped. "Resume" requeues the same job; it continues where it stopped. */
export function AdminJobsPage() {
  const queryClient = useQueryClient()
  const jobs = useQuery({
    queryKey: ['jobs', 'resumable'],
    queryFn: () => apiGet<ResumableJob[]>('/jobs/resumable'),
  })
  const resume = useMutation({
    mutationFn: (id: string) => apiSend<{ job_id: string }>('POST', `/jobs/${id}/resume`),
    onSettled: () => void queryClient.invalidateQueries({ queryKey: ['jobs', 'resumable'] }),
  })
  const close = useMutation({
    mutationFn: (id: string) => apiSend<{ job_id: string }>('POST', `/jobs/${id}/close`),
    onSettled: () => void queryClient.invalidateQueries({ queryKey: ['jobs', 'resumable'] }),
  })

  if (jobs.error) return <ErrorNotice error={jobs.error} />
  if (!jobs.data) return <p className="text-sm text-muted-foreground">Loading…</p>

  return (
    <section className="max-w-4xl space-y-4">
      <div className="space-y-1">
        <h1 className="text-xl font-semibold">Stopped jobs</h1>
        <p className="text-sm text-muted-foreground">
          Jobs stopped by the AI service. Resume one once the quota has reset or the service is back.
          It continues from where it stopped, without repeating finished work. Close one that is
          no longer needed: it leaves this list and its history is kept.
        </p>
      </div>
      {resume.error && <ErrorNotice error={resume.error} />}
      {close.error && <ErrorNotice error={close.error} />}
      {jobs.data.length === 0 ? (
        <p className="text-sm">No stopped jobs.</p>
      ) : (
        <table className="w-full text-sm">
          <thead className="text-left text-muted-foreground">
            <tr>
              <th className="py-1">Job</th>
              <th>Course</th>
              <th>Requested by</th>
              <th>Reason</th>
              <th>Stopped</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {jobs.data.map((j) => (
              <tr key={j.execution_id} className="border-t border-border">
                <td className="py-2">{j.graph}</td>
                <td>
                  {j.course_code ?? '—'}
                  {j.section ? ` · ${j.section}` : ''}
                </td>
                <td>{j.requested_by_name || '—'}</td>
                <td>
                  <Badge variant="warning">{REASONS[j.error_code ?? ''] ?? j.error_code}</Badge>
                </td>
                <td>{j.ended_at ? new Date(j.ended_at).toLocaleString() : '—'}</td>
                <td className="space-x-2 whitespace-nowrap text-right">
                  <Button
                    size="sm"
                    disabled={resume.isPending || close.isPending}
                    onClick={() => resume.mutate(j.execution_id)}
                  >
                    Resume
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={resume.isPending || close.isPending}
                    onClick={() => close.mutate(j.execution_id)}
                  >
                    Close
                  </Button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  )
}
