import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState, type DragEvent } from 'react'
import { Link, useParams } from 'react-router'

import { ErrorNotice } from '@/components/ErrorNotice'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { apiUpload } from '@/lib/api'
import { BUSY_LABEL, ERROR_LABELS, FINISHED, JOB_LABELS, useJob, useVersions } from '@/lib/syllabus'

const ACCEPT = '.pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document'
const MAX_BYTES = 20 * 1024 * 1024

type Accepted = { job_id: string; source_document_id: string; duplicate: boolean }

/** Upload a syllabus for one offering, follow the extraction job, list versions. */
export function OfferingSyllabusPage() {
  const { offeringId = '' } = useParams()
  const queryClient = useQueryClient()
  const versions = useVersions(offeringId)
  const [jobId, setJobId] = useState<string | null>(null)
  const [progress, setProgress] = useState<number | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [dragging, setDragging] = useState(false)
  const input = useRef<HTMLInputElement>(null)
  const job = useJob(jobId)

  const finished = job.data && FINISHED.includes(job.data.status)
  useEffect(() => {
    if (finished) void queryClient.invalidateQueries({ queryKey: ['syllabus-versions', offeringId] })
  }, [finished, offeringId, queryClient])

  async function send(file: File) {
    setError(null)
    if (file.size > MAX_BYTES) {
      setError(new Error('The file is larger than 20 MB.'))
      return
    }
    setProgress(0)
    try {
      const { body } = await apiUpload<Accepted>(`/offerings/${offeringId}/syllabus/uploads`, file, setProgress)
      setJobId(body.job_id)
    } catch (e) {
      setError(e)
    } finally {
      setProgress(null)
    }
  }

  function onDrop(e: DragEvent) {
    e.preventDefault()
    setDragging(false)
    const file = e.dataTransfer.files[0]
    if (file) void send(file)
  }

  const versionId = job.data?.result.syllabus_version_id

  return (
    <section className="max-w-3xl space-y-6">
      <div className="space-y-1">
        <Link to="/offerings" className="text-sm underline">
          ← Offerings
        </Link>
        <h1 className="text-xl font-semibold">Syllabus</h1>
        <Link to={`/offerings/${offeringId}/lesson-plans`} className="text-sm underline">
          Lesson plans →
        </Link>{' '}
        <Link to={`/offerings/${offeringId}/course-file`} className="text-sm underline">
          Course file →
        </Link>{' '}
        <Link to={`/offerings/${offeringId}/question-papers`} className="text-sm underline">
          Question papers →
        </Link>{' '}
        <Link to={`/offerings/${offeringId}/materials`} className="text-sm underline">
          Lecture material →
        </Link>
      </div>

      <div
        onDragOver={(e) => {
          e.preventDefault()
          setDragging(true)
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={onDrop}
        className={`rounded-md border-2 border-dashed p-8 text-center ${dragging ? 'border-primary bg-black/5' : 'border-border'}`}
      >
        <p className="text-sm">Drag the syllabus here (PDF or Word .docx, up to 20 MB, 60 pages).</p>
        <Button variant="outline" size="sm" className="mt-3" onClick={() => input.current?.click()} disabled={progress !== null}>
          Choose a file
        </Button>
        <input
          ref={input}
          type="file"
          accept={ACCEPT}
          className="hidden"
          onChange={(e) => {
            const file = e.target.files?.[0]
            if (file) void send(file)
            e.target.value = ''
          }}
        />
        {progress !== null && (
          <div className="mt-4 space-y-1">
            <div className="h-2 w-full rounded bg-black/10">
              <div className="h-2 rounded bg-primary" style={{ width: `${progress}%` }} />
            </div>
            <p className="text-xs text-muted-foreground">Uploading… {progress}%</p>
          </div>
        )}
      </div>

      {error ? <ErrorNotice error={error} /> : null}

      {job.data && (
        <div role="status" className="space-y-2 rounded-md border border-border p-4 text-sm">
          <div className="flex items-center gap-2">
            <Badge variant={job.data.status === 'failed' ? 'error' : job.data.status === 'done' ? 'success' : job.data.status === 'needs_attention' ? 'warning' : 'default'}>
              {job.data.status}
            </Badge>
            <span>
              {job.data.status === 'running' && job.data.status_detail === 'llm_busy'
                ? BUSY_LABEL
                : JOB_LABELS[job.data.status]}
            </span>
          </div>
          {job.data.error_code && (
            <p className="text-muted-foreground">{ERROR_LABELS[job.data.error_code] ?? job.data.error_code}</p>
          )}
          {versionId && (
            <Link className="underline" to={`/syllabus/${versionId}`}>
              Review the extracted syllabus
              {job.data.result.errors ? ` (${job.data.result.errors} to fix)` : ''}
            </Link>
          )}
        </div>
      )}

      <div className="space-y-2">
        <h2 className="font-medium">Versions</h2>
        {versions.error ? (
          <ErrorNotice error={versions.error} />
        ) : !versions.data?.length ? (
          <p className="text-sm text-muted-foreground">No syllabus yet.</p>
        ) : (
          <ul className="divide-y divide-border rounded-md border border-border text-sm">
            {versions.data.map((v) => (
              <li key={v.id} className="flex items-center justify-between px-4 py-2">
                <Link to={`/syllabus/${v.id}`} className="underline">
                  Version {v.version}
                </Link>
                <span className="flex gap-2">
                  <Badge variant={v.status === 'locked' ? 'success' : 'default'}>{v.status}</Badge>
                  {v.errors > 0 && <Badge variant="error">{v.errors} errors</Badge>}
                  {v.warnings > 0 && <Badge variant="warning">{v.warnings} warnings</Badge>}
                </span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  )
}
