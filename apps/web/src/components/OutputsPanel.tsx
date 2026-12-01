import { useMutation } from '@tanstack/react-query'

import { ErrorNotice } from '@/components/ErrorNotice'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { apiGet } from '@/lib/api'
import { type EntityType, useOutputs } from '@/lib/outputs'

/** Rendered DOCX/PDF versions of an approved document, with short-lived download links. */
export function OutputsPanel({ entityType, entityId }: { entityType: EntityType; entityId: string }) {
  const outputs = useOutputs(entityType, entityId)
  const download = useMutation({
    mutationFn: ({ id, format }: { id: string; format: 'pdf' | 'docx' | 'answer_key_pdf' | 'answer_key_docx' }) =>
      apiGet<{ url: string }>(`/outputs/${id}/download?format=${format}`),
    onSuccess: (r) => window.open(r.url, '_blank', 'noopener'),
  })

  return (
    <div className="space-y-2 rounded-md border border-border p-3">
      <h2 className="font-medium">Documents</h2>
      {outputs.error && <ErrorNotice error={outputs.error} />}
      {download.error && <ErrorNotice error={download.error} />}
      {outputs.data && outputs.data.length === 0 && (
        <p className="text-sm text-muted-foreground">Preparing the Word and PDF files…</p>
      )}
      <ul className="space-y-2 text-sm">
        {outputs.data?.map((o) => (
          <li key={o.id} className="flex flex-wrap items-center gap-2">
            <span>
              Version {o.version} · template {o.template_version} ·{' '}
              {new Date(o.created_at).toLocaleString()}
            </span>
            {o.has_docx && (
              <Button size="sm" variant="outline" disabled={download.isPending} onClick={() => download.mutate({ id: o.id, format: 'docx' })}>
                Word
              </Button>
            )}
            {o.has_pdf && (
              <Button size="sm" variant="outline" disabled={download.isPending} onClick={() => download.mutate({ id: o.id, format: 'pdf' })}>
                PDF
              </Button>
            )}
            {o.has_answer_key && (
              <Button
                size="sm"
                variant="outline"
                title="Quiz answers: faculty and HoD only; never sent to Drive or Forms"
                disabled={download.isPending}
                onClick={() => download.mutate({ id: o.id, format: 'answer_key_pdf' })}
              >
                Answer key (PDF)
              </Button>
            )}
            {o.delivered_at ? (
              <>
                <Badge variant="success">On Drive</Badge>
                {o.drive_pdf_link?.startsWith('https://') ? (
                  <a className="underline" href={o.drive_pdf_link} target="_blank" rel="noreferrer">
                    Open in Drive
                  </a>
                ) : (
                  <span className="text-xs text-muted-foreground">{o.drive_folder_path}</span>
                )}
              </>
            ) : (
              <Badge>Not released</Badge>
            )}
          </li>
        ))}
      </ul>
    </div>
  )
}
