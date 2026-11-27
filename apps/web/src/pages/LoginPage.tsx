import { Button } from '@/components/ui/button'

/**
 * Placeholder login page.
 * TODO(phase-2): Supabase Auth with Google, restricted to the VIIT domain.
 */
export function LoginPage() {
  return (
    <main className="flex min-h-screen items-center justify-center p-6">
      <div className="w-full max-w-sm space-y-6 rounded-md border border-border p-8 text-center">
        <div className="space-y-1">
          <h1 className="text-xl font-semibold">VIIT Academic Content Studio</h1>
          <p className="text-sm text-muted-foreground">
            Lesson plans, course files, question papers and lecture material.
          </p>
        </div>
        <Button className="w-full" disabled>
          Sign in with your VIIT Google account
        </Button>
        <p className="text-xs text-muted-foreground">Sign-in is not enabled yet.</p>
      </div>
    </main>
  )
}
