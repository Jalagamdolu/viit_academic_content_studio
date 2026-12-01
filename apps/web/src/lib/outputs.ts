import { useQuery } from '@tanstack/react-query'

import { apiGet } from '@/lib/api'

export type EntityType = 'lesson_plan' | 'course_file' | 'lecture_material'

export type Output = {
  id: string
  entity_type: EntityType
  entity_id: string
  version: number
  template_version: string | null
  created_at: string
  has_docx: boolean
  has_pdf: boolean
  has_answer_key?: boolean
  drive_pdf_link: string | null
  drive_folder_path: string | null
  delivered_at: string | null
}

export function useOutputs(entityType: EntityType, entityId: string, enabled = true) {
  return useQuery({
    queryKey: ['outputs', entityType, entityId],
    queryFn: () => apiGet<Output[]>(`/outputs?entity_type=${entityType}&entity_id=${entityId}`),
    enabled: enabled && !!entityId,
    // rendering/delivery run in the worker: check back while nothing is there yet
    refetchInterval: (q) => {
      const rows = q.state.data
      return !rows || rows.length === 0 || rows.some((r) => !r.delivered_at) ? 5000 : false
    },
  })
}

export type SectionState = 'done' | 'pending' | 'missing'

export type Section = {
  key: string
  title: string
  state: SectionState
  required: boolean
  reason: string
}

export type Completeness = { rules_version: string; complete: boolean; sections: Section[] }

export type Approval = { to_state: string; actor_name: string | null; comment: string | null; created_at: string }

export type CourseFile = {
  id: string
  version: number
  status: 'draft' | 'submitted' | 'changes_requested' | 'approved' | 'released'
  syllabus_version_id: string | null
  co_po_matrix_id: string | null
  lesson_plan_id: string | null
  checklist: Completeness | null
  approvals: Approval[]
  can_refresh: boolean
  can_submit: boolean
  can_review: boolean
  can_release: boolean
}

export type CourseFileView = {
  offering_id: string
  course_code: string
  course_title: string
  academic_year: string
  section: string
  live: Completeness | null
  links: { syllabus_version_id: string | null; lesson_plan_id: string | null }
  current: CourseFile | null
  can_create: boolean
}

export function useCourseFile(offeringId: string) {
  return useQuery({
    queryKey: ['course-file', offeringId],
    queryFn: () => apiGet<CourseFileView>(`/offerings/${offeringId}/course-file`),
  })
}

export type LintIssue = { code: string; message: string; field: string | null }

export type TemplateVersion = {
  id: string
  template_type: EntityType
  version: string
  active: boolean
  built_in: boolean
  original_filename: string | null
  sha256: string | null
  lint_passed: boolean
  lint_report: { passed: boolean; placeholders: string[]; required: string[]; issues: LintIssue[] } | null
  created_at: string
  activated_at: string | null
  uploaded_by_name: string | null
}

export type TemplateType = {
  template_type: EntityType
  required: string[]
  allowed: string[]
  versions: TemplateVersion[]
}

export const TYPE_LABELS: Record<EntityType, string> = {
  lesson_plan: 'Lesson plan',
  course_file: 'Course file',
  lecture_material: 'Lecture notes',
}
