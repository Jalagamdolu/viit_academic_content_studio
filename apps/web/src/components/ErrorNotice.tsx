import { ForbiddenError } from '@/lib/api'

/** Shows API errors; 403 gets a plain "not allowed" message. */
export function ErrorNotice({ error }: { error: unknown }) {
  const forbidden = error instanceof ForbiddenError
  const message =
    error instanceof Error ? error.message : 'Something went wrong. Please try again.'
  return (
    <div role="alert" className="max-w-lg rounded-md border border-border p-4 text-sm">
      <p className="font-medium">{forbidden ? 'Not allowed' : 'Something went wrong'}</p>
      <p className="text-muted-foreground">{message}</p>
    </div>
  )
}
