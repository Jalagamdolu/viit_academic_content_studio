import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useEffect, useMemo, useState } from 'react'
import { Link, useParams } from 'react-router'

import { ErrorNotice } from '@/components/ErrorNotice'
import { JobStatus } from '@/components/JobStatus'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { apiSend } from '@/lib/api'
import { cellKey, LEVELS, useCoPo, type CoPoMatrix } from '@/lib/module1'
import { FINISHED, useJob } from '@/lib/syllabus'

/** CO x PO/PSO grid: AI suggestion, faculty edits, Python averages, confirm. */
export function CoPoPage() {
  const { versionId = '' } = useParams()
  const queryClient = useQueryClient()
  const matrix = useCoPo(versionId)
  const [edits, setEdits] = useState<Record<string, number>>({})
  const [jobId, setJobId] = useState<string | null>(null)
  const job = useJob(jobId ?? matrix.data?.job_id ?? null)

  const finished = job.data && FINISHED.includes(job.data.status)
  useEffect(() => {
    if (finished) void queryClient.invalidateQueries({ queryKey: ['co-po', versionId] })
  }, [finished, queryClient, versionId])

  const onSaved = (m: CoPoMatrix) => {
    setEdits({})
    queryClient.setQueryData(['co-po', versionId], m)
  }
  const suggest = useMutation({
    mutationFn: () => apiSend<{ job_id: string }>('POST', `/syllabus-versions/${versionId}/co-po/suggest`),
    onSuccess: (r) => {
      setJobId(r.job_id)
      void queryClient.invalidateQueries({ queryKey: ['co-po', versionId] })
    },
  })
  const save = useMutation({
    mutationFn: () =>
      apiSend<CoPoMatrix>('PUT', `/co-po-matrices/${matrix.data?.id}/cells`, {
        cells: Object.entries(edits).map(([k, level]) => {
          const [co_code, outcome_code] = k.split('|')
          return { co_code, outcome_code, level }
        }),
      }),
    onSuccess: onSaved,
  })
  const confirm = useMutation({
    mutationFn: () => apiSend<CoPoMatrix>('POST', `/co-po-matrices/${matrix.data?.id}/confirm`),
    onSuccess: onSaved,
  })

  const cells = useMemo(() => new Map((matrix.data?.cells ?? []).map((c) => [cellKey(c.co_code, c.outcome_code), c])), [matrix.data])
  if (matrix.error) return <ErrorNotice error={matrix.error} />
  if (!matrix.data) return <p className="text-sm text-muted-foreground">Loading…</p>
  const m = matrix.data
  const dirty = Object.keys(edits).length > 0
  const errors = m.validation_report?.issues.filter((i) => i.severity === 'error') ?? []

  return (
    <section className="space-y-4">
      <div className="space-y-1">
        <Link to={`/syllabus/${versionId}`} className="text-sm underline">
          ← Syllabus
        </Link>
        <h1 className="text-xl font-semibold">CO–PO matrix</h1>
        <p className="text-sm text-muted-foreground">
          0 = no link, 1 = slight, 2 = moderate, 3 = substantial. Hover a cell to see the AI's reason. Averages are computed by
          the system ({m.averaging_method.replace('_', ' ')}).
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Badge variant={m.status === 'confirmed' ? 'success' : 'default'}>{m.status === 'none' ? 'not started' : m.status}</Badge>
        {dirty && <Badge variant="warning">Unsaved changes</Badge>}
        <span className="ml-auto flex gap-2">
          {m.can_suggest && (
            <Button size="sm" variant="outline" onClick={() => suggest.mutate()} disabled={suggest.isPending}>
              Suggest levels with AI
            </Button>
          )}
          {m.can_edit && (
            <Button size="sm" variant="outline" onClick={() => save.mutate()} disabled={!dirty || save.isPending}>
              Save changes
            </Button>
          )}
          {m.status === 'draft' && m.can_edit && (
            <Button size="sm" onClick={() => confirm.mutate()} disabled={dirty || !m.can_confirm || confirm.isPending}>
              Confirm matrix
            </Button>
          )}
        </span>
      </div>
      {job.data && !FINISHED.includes(job.data.status) && <JobStatus job={job.data} />}
      {[suggest.error, save.error, confirm.error].map((e, k) => (e ? <ErrorNotice key={k} error={e} /> : null))}
      {m.status === 'draft' && errors.length > 0 && (
        <p className="text-xs text-red-700">{errors.length} cells still need a level before you can confirm.</p>
      )}

      <div className="overflow-x-auto">
        <table className="text-sm">
          <thead>
            <tr>
              <th className="px-2 py-1 text-left font-medium">CO</th>
              {m.outcomes.map((o) => (
                <th key={o.code} className="px-2 py-1 font-medium" title={o.statement}>
                  {o.code}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {m.course_outcomes.map((co) => (
              <tr key={co.code} className="border-t border-border">
                <td className="px-2 py-1 font-medium" title={co.statement}>
                  {co.code}
                </td>
                {m.outcomes.map((o) => {
                  const k = cellKey(co.code, o.code)
                  const c = cells.get(k)
                  const level = edits[k] ?? c?.level ?? null
                  const value = level === null ? '' : String(level)
                  return (
                    <td key={o.code} className="px-1 py-1 text-center" title={c?.justification ?? ''}>
                      <select
                        aria-label={`${co.code} ${o.code}`}
                        className={`rounded border px-1 py-0.5 ${c?.set_by === 'ai' && edits[k] === undefined ? 'border-dashed' : 'border-border'} ${level === null ? 'bg-red-50' : ''}`}
                        value={value}
                        disabled={!m.can_edit}
                        onChange={(e) => setEdits((prev) => ({ ...prev, [k]: Number(e.target.value) }))}
                      >
                        <option value="" disabled>
                          –
                        </option>
                        {LEVELS.map((l) => (
                          <option key={l} value={l}>
                            {l}
                          </option>
                        ))}
                      </select>
                    </td>
                  )
                })}
              </tr>
            ))}
            <tr className="border-t-2 border-border font-medium">
              <td className="px-2 py-1">Average</td>
              {m.outcomes.map((o) => (
                <td key={o.code} className="px-2 py-1 text-center">
                  {m.averages[o.code] ?? '–'}
                </td>
              ))}
            </tr>
          </tbody>
        </table>
      </div>
      <p className="text-xs text-muted-foreground">Dashed cells are AI suggestions you have not changed.</p>
    </section>
  )
}
