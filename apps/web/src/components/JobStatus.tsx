import { Badge } from '@/components/ui/badge'
import { BUSY_LABEL, ERROR_LABELS, type Job } from '@/lib/syllabus'

const LABELS: Record<Job['status'], string> = {
  queued: 'Waiting to start',
  running: 'Working…',
  needs_attention: 'Done: some items need your attention',
  failed: 'Failed',
  done: 'Done',
  cancelled: 'Cancelled',
}

/** One-line status for any background job (shows "AI service busy, retrying" while retrying). */
export function JobStatus({ job }: { job: Job }) {
  const variant =
    job.status === 'failed' ? 'error' : job.status === 'done' ? 'success' : job.status === 'needs_attention' ? 'warning' : 'default'
  return (
    <div role="status" className="space-y-1 rounded-md border border-border p-3 text-sm">
      <div className="flex items-center gap-2">
        <Badge variant={variant}>{job.status}</Badge>
        <span>{job.status === 'running' && job.status_detail === 'llm_busy' ? BUSY_LABEL : LABELS[job.status]}</span>
      </div>
      {job.error_code && <p className="text-muted-foreground">{ERROR_LABELS[job.error_code] ?? job.error_code}</p>}
    </div>
  )
}
