import { useQuery } from '@tanstack/react-query'

import { apiGet } from '@/lib/api'
import type { Issue, Report } from '@/lib/syllabus'

export type CoPoCell = {
  co_code: string
  outcome_code: string
  level: number | null
  justification: string | null
  set_by: 'ai' | 'faculty'
}

export type CoPoMatrix = {
  id: string | null
  syllabus_version_id: string
  status: 'none' | 'draft' | 'confirmed'
  course_outcomes: { code: string; statement: string }[]
  outcomes: { code: string; statement: string; kind: 'po' | 'pso' }[]
  cells: CoPoCell[]
  averages: Record<string, number | null>
  averaging_method: string
  validation_report: Report | null
  job_id: string | null
  can_edit: boolean
  can_suggest: boolean
  can_confirm: boolean
}

export type AllocationSummary = {
  first_date: string | null
  last_date: string | null
  slots_available: number
  lab_slots: number
  hours_planned: number
  teaching_sessions: number
  buffer_sessions: number
  shortfall_hours: number
  surplus_slots: number
  units: { unit_index: number; unit_id: string; hours: number; teaching_sessions: number; buffer_sessions: number }[]
}

export type Session = {
  id: string
  session_no: number
  date: string
  weekday: number
  start_period: number
  periods: number
  unit_index: number
  unit_title: string
  topic_titles: string[]
  is_buffer: boolean
  title: string
  objective: string | null
  method: string | null
  activity: string | null
  co_codes: string[]
  references: string[]
}

export type LessonPlan = {
  id: string
  offering_id: string
  version: number
  status: 'draft' | 'submitted' | 'changes_requested' | 'approved' | 'released'
  allocation: AllocationSummary | null
  allocation_issues: Issue[]
  sessions: Session[]
  validation_report: Report | null
  drafted_by: { model: string; calls: number }[]
  approvals: { from_state: string; to_state: string; actor_name: string | null; comment: string | null; created_at: string }[]
  methods: string[]
  course_outcomes: { code: string; statement: string }[]
  books: string[]
  can_edit: boolean
  can_submit: boolean
  can_review: boolean
  can_release: boolean
}

export type Readiness = {
  syllabus_version_id: string | null
  syllabus_status: string | null
  matrix_status: string
  can_generate: boolean
  plans: { id: string; version: number; status: string; sessions: number; errors: number; created_at: string }[]
}

export const WEEKDAYS = ['', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
export const LEVELS = [0, 1, 2, 3]

export function useCoPo(versionId: string) {
  return useQuery({
    queryKey: ['co-po', versionId],
    queryFn: () => apiGet<CoPoMatrix>(`/syllabus-versions/${versionId}/co-po`),
  })
}

export function usePlan(planId: string) {
  return useQuery({ queryKey: ['lesson-plan', planId], queryFn: () => apiGet<LessonPlan>(`/lesson-plans/${planId}`) })
}

export function useReadiness(offeringId: string) {
  return useQuery({
    queryKey: ['lesson-plans', offeringId],
    queryFn: () => apiGet<Readiness>(`/offerings/${offeringId}/lesson-plans`),
  })
}

/** Index of a CO x outcome cell. */
export function cellKey(co: string, outcome: string): string {
  return `${co}|${outcome}`
}

/** Issues for one session, keyed by the "sessions[i]" path the rules use. */
export function sessionIssues(report: Report | null, sessionNo: number): Issue[] {
  return (report?.issues ?? []).filter((i) => i.path === `sessions[${sessionNo - 1}]`)
}
