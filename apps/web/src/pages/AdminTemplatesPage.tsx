import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'

import { ErrorNotice } from '@/components/ErrorNotice'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { apiGet, apiSend, apiUpload } from '@/lib/api'
import { type EntityType, TYPE_LABELS, type TemplateType, type TemplateVersion } from '@/lib/outputs'

function Upload({ type }: { type: EntityType }) {
  const queryClient = useQueryClient()
  const [progress, setProgress] = useState<number | null>(null)
  const upload = useMutation({
    mutationFn: (file: File) => apiUpload<TemplateVersion>(`/templates/${type}/versions`, file, setProgress),
    onSettled: () => {
      setProgress(null)
      void queryClient.invalidateQueries({ queryKey: ['templates'] })
    },
  })
  return (
    <div className="space-y-1">
      <input
        type="file"
        accept=".docx,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        aria-label={`Upload a ${TYPE_LABELS[type]} template`}
        onChange={(e) => {
          const file = e.target.files?.[0]
          if (file) upload.mutate(file)
          e.target.value = ''
        }}
      />
      {progress !== null && <p className="text-xs text-muted-foreground">Uploading… {progress}%</p>}
      {upload.error && <ErrorNotice error={upload.error} />}
    </div>
  )
}

function Version({ v }: { v: TemplateVersion }) {
  const queryClient = useQueryClient()
  const activate = useMutation({
    mutationFn: () => apiSend<TemplateVersion>('POST', `/templates/${v.id}/activate`),
    onSettled: () => void queryClient.invalidateQueries({ queryKey: ['templates'] }),
  })
  return (
    <li className="space-y-1 border-t border-border py-2">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span className="font-medium">{v.version}</span>
        {v.active && <Badge variant="success">active</Badge>}
        {v.built_in && <Badge>built-in placeholder</Badge>}
        {v.lint_passed ? <Badge variant="success">check passed</Badge> : <Badge variant="error">check failed</Badge>}
        <span className="text-muted-foreground">
          {v.original_filename ?? ''} {v.uploaded_by_name ? `· ${v.uploaded_by_name}` : ''} · {new Date(v.created_at).toLocaleString()}
        </span>
        {!v.active && (
          <Button size="sm" className="ml-auto" disabled={!v.lint_passed || activate.isPending} onClick={() => activate.mutate()}>
            Activate
          </Button>
        )}
      </div>
      {v.lint_report && (
        <div className="text-xs">
          <p className="text-muted-foreground">Placeholders: {v.lint_report.placeholders.join(', ') || 'none'}</p>
          {v.lint_report.issues.map((i, k) => (
            <p key={k} className="text-red-700">
              ✕ {i.code}: {i.message}
            </p>
          ))}
        </div>
      )}
      {activate.error && <ErrorNotice error={activate.error} />}
    </li>
  )
}

/** Admin: upload VIIT's Word templates as new versions, see the check report, activate. */
export function AdminTemplatesPage() {
  const templates = useQuery({ queryKey: ['templates'], queryFn: () => apiGet<TemplateType[]>('/templates') })
  if (templates.error) return <ErrorNotice error={templates.error} />
  if (!templates.data) return <p className="text-sm text-muted-foreground">Loading…</p>
  return (
    <section className="max-w-4xl space-y-5">
      <div className="space-y-1">
        <h1 className="text-xl font-semibold">Word templates</h1>
        <p className="text-sm text-muted-foreground">
          Upload a .docx as a new version. It is checked (placeholders, required fields, a test render) and can be
          activated only if the check passes. One version is active per type; older versions are kept.
        </p>
      </div>
      {templates.data.map((t) => (
        <div key={t.template_type} className="space-y-2 rounded-md border border-border p-3">
          <h2 className="font-medium">{TYPE_LABELS[t.template_type]}</h2>
          <p className="text-xs text-muted-foreground">
            Required placeholders: {t.required.join(', ')}. Allowed: {t.allowed.join(', ')}.
          </p>
          <Upload type={t.template_type} />
          <ul>
            {t.versions.map((v) => (
              <Version key={v.id} v={v} />
            ))}
          </ul>
        </div>
      ))}
    </section>
  )
}
