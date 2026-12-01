import { useQuery } from '@tanstack/react-query'

import { apiGet } from '@/lib/api'

export type Topic = { title: string; hours: number | null }
export type Unit = { number: number | null; title: string; hours: number | null; topics: Topic[] }
export type CourseOutcome = { code: string; statement: string }

export type SyllabusContent = {
  course_code: string | null
  course_title: string | null
  printed_total_hours: number | null
  units: Unit[]
  course_outcomes: CourseOutcome[]
  textbooks: string[]
  reference_books: string[]
}

export type Issue = { code: string; severity: 'error' | 'warning'; message: string; path: string }
export type Report = { rules_version: string; passed: boolean; issues: Issue[] }

export type SyllabusVersion = {
  id: string
  offering_id: string
  offering_course_code: string
  version: number
  status: 'draft' | 'confirmed' | 'locked'
  content: SyllabusContent
  validation_report: Report | null
  source_document: {
    id: string
    original_filename: string | null
    mime: string
    page_count: number | null
    is_scanned: boolean | null
    parse_status: string
  } | null
  llm_call_id: number | null
  last_edited_by: string | null
  confirmed_at: string | null
  can_edit: boolean
  can_confirm: boolean
  needs_course_code_ack: boolean
}

export type VersionSummary = {
  id: string
  version: number
  status: string
  errors: number
  warnings: number
  source_document_id: string | null
  created_at: string
  confirmed_at: string | null
}

export type JobStatus = 'queued' | 'running' | 'needs_attention' | 'failed' | 'done' | 'cancelled'
export type Job = {
  id: string
  status: JobStatus
  status_detail: 'llm_busy' | null
  error_code: string | null
  source_document_id: string | null
  result: {
    syllabus_version_id?: string
    lesson_plan_id?: string
    question_paper_id?: string
    lecture_material_id?: string
    matrix_id?: string
    errors?: number
    warnings?: number
  }
  attempts: number
}

export type Offering = {
  id: string
  course_id: string
  department_id: string
  academic_year: string
  semester: number
  section: string
  faculty_id: string | null
}

export type Course = { id: string; code: string; title: string }

export const BUSY_LABEL = 'AI service busy, retrying…'

export const FINISHED: JobStatus[] = ['done', 'needs_attention', 'failed', 'cancelled']

export const JOB_LABELS: Record<JobStatus, string> = {
  queued: 'Waiting to start',
  running: 'Reading the syllabus…',
  needs_attention: 'Done: some items need your attention',
  failed: 'Failed',
  done: 'Done',
  cancelled: 'Cancelled',
}

/** Plain-language messages for worker error codes. */
export const ERROR_LABELS: Record<string, string> = {
  LLM_INVALID_JSON: 'The AI could not produce a usable result. Try uploading again.',
  LLM_UNAVAILABLE: 'The AI service is busy. Try again in a few minutes.',
  LLM_QUOTA_EXHAUSTED: 'The AI service has used up its daily quota. This job is paused and can be resumed after the quota resets.',
  LLM_BUDGET_EXCEEDED: 'This document used up its processing budget.',
  LLM_NOT_CONFIGURED: 'AI extraction is not configured on the server.',
  LLM_REQUEST_REJECTED: 'The AI service refused this document.',
  DOCX_CONVERSION_FAILED: 'The Word file could not be converted to PDF.',
  NOT_AUTHORIZED: 'You no longer have access to this offering.',
  JOB_TIMEOUT: 'Processing took too long.',
}

export function useVersion(id: string) {
  return useQuery({ queryKey: ['syllabus-version', id], queryFn: () => apiGet<SyllabusVersion>(`/syllabus-versions/${id}`) })
}

export function useVersions(offeringId: string) {
  return useQuery({
    queryKey: ['syllabus-versions', offeringId],
    queryFn: () => apiGet<VersionSummary[]>(`/offerings/${offeringId}/syllabus/versions`),
  })
}

export function useJob(id: string | null) {
  return useQuery({
    queryKey: ['job', id],
    queryFn: () => apiGet<Job>(`/jobs/${id}`),
    enabled: id !== null,
    refetchInterval: (q) => (q.state.data && FINISHED.includes(q.state.data.status) ? false : 2000),
  })
}

/** Issues grouped by the path they point at ("units[0].topics[1]", "course_outcomes[2]", ...). */
export function issuesByPath(report: Report | null): Map<string, Issue[]> {
  const map = new Map<string, Issue[]>()
  for (const issue of report?.issues ?? []) {
    const list = map.get(issue.path) ?? []
    list.push(issue)
    map.set(issue.path, list)
  }
  return map
}
