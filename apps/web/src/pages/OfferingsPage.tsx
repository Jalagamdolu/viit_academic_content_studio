import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'

import { ErrorNotice } from '@/components/ErrorNotice'
import { apiGet } from '@/lib/api'
import type { Course, Offering } from '@/lib/syllabus'

/** The offerings this user can see (faculty: their own; HoD: their department). */
export function OfferingsPage() {
  const offerings = useQuery({ queryKey: ['offerings'], queryFn: () => apiGet<Offering[]>('/offerings') })
  const courses = useQuery({ queryKey: ['courses'], queryFn: () => apiGet<Course[]>('/courses') })

  if (offerings.error) return <ErrorNotice error={offerings.error} />
  if (offerings.isPending) return <p className="text-sm text-muted-foreground">Loading offerings…</p>
  const byId = new Map((courses.data ?? []).map((c) => [c.id, c]))

  return (
    <section className="max-w-3xl space-y-4">
      <h1 className="text-xl font-semibold">Course offerings</h1>
      {offerings.data.length === 0 ? (
        <p className="text-sm text-muted-foreground">No offerings are assigned to you yet.</p>
      ) : (
        <ul className="divide-y divide-border rounded-md border border-border">
          {offerings.data.map((o) => {
            const course = byId.get(o.course_id)
            return (
              <li key={o.id}>
                <Link to={`/offerings/${o.id}`} className="flex items-center justify-between px-4 py-3 hover:bg-black/5">
                  <span>
                    <span className="font-medium">{course?.code ?? 'Course'}</span>{' '}
                    <span>{course?.title}</span>
                  </span>
                  <span className="text-sm text-muted-foreground">
                    {o.academic_year} · Sem {o.semester} · Section {o.section}
                  </span>
                </Link>
              </li>
            )
          })}
        </ul>
      )}
    </section>
  )
}
