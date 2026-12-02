import { renderToString } from 'react-dom/server'
import { MemoryRouter } from 'react-router'
import { describe, expect, it } from 'vitest'

import type { CourseFileView } from '@/lib/outputs'
import { Checklist } from '@/pages/CourseFilePage'

const view = {
  offering_id: 'o1',
  links: { syllabus_version_id: null, lesson_plan_id: null },
} as unknown as CourseFileView

describe('Course-file checklist', () => {
  it('shows "(not required yet)" only on optional sections that are not done', () => {
    const html = renderToString(
      <MemoryRouter>
        <Checklist
          view={view}
          report={{
            rules_version: 'course-file-rules-v2',
            complete: true,
            sections: [
              { key: 'resources', title: 'Resources', state: 'done', required: false, reason: 'Released.' },
              { key: 'assignments', title: 'Assignments', state: 'pending', required: false, reason: 'Later.' },
            ],
          }}
        />
      </MemoryRouter>,
    )
    expect(html.match(/not required yet/g)?.length).toBe(1)
    expect(html.indexOf('not required yet')).toBeGreaterThan(html.indexOf('Assignments'))
  })
})
