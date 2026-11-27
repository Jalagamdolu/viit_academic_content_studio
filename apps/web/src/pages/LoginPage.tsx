import { useState, type FormEvent } from 'react'
import { Navigate, useLocation } from 'react-router'

import { useAuth } from '@/auth/context'
import { Button } from '@/components/ui/button'

const inputClass =
  'w-full rounded-md border border-border bg-background px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-primary/30'

/**
 * Local and staging: email + password test users (Supabase Auth).
 * Production: Google sign-in restricted to the VIIT domain (TODO(VIIT) #6).
 */
export function LoginPage() {
  const auth = useAuth()
  const location = useLocation()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  if (auth.session) {
    const from = (location.state as { from?: string } | null)?.from ?? '/'
    return <Navigate to={from} replace />
  }

  async function onSubmit(event: FormEvent) {
    event.preventDefault()
    setBusy(true)
    setError(await auth.signInWithPassword(email, password))
    setBusy(false)
  }

  return (
    <main className="flex min-h-screen items-center justify-center p-6">
      <div className="w-full max-w-sm space-y-6 rounded-md border border-border p-8">
        <div className="space-y-1 text-center">
          <h1 className="text-xl font-semibold">VIIT Academic Content Studio</h1>
          <p className="text-sm text-muted-foreground">
            Lesson plans, course files, question papers and lecture material.
          </p>
        </div>

        {auth.googleEnabled && (
          <Button className="w-full" onClick={() => void auth.signInWithGoogle()}>
            Sign in with your VIIT Google account
          </Button>
        )}

        <form className="space-y-3" onSubmit={(e) => void onSubmit(e)}>
          <label className="block space-y-1 text-sm">
            <span>Email</span>
            <input
              className={inputClass}
              type="email"
              autoComplete="username"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
          </label>
          <label className="block space-y-1 text-sm">
            <span>Password</span>
            <input
              className={inputClass}
              type="password"
              autoComplete="current-password"
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </label>
          {error && (
            <p role="alert" className="text-sm text-red-700">
              {error}
            </p>
          )}
          <Button className="w-full" type="submit" disabled={busy || !auth.configured}>
            {busy ? 'Signing in…' : 'Sign in'}
          </Button>
        </form>

        {!auth.configured && (
          <p className="text-center text-xs text-muted-foreground">
            Sign-in is not configured (VITE_SUPABASE_URL / VITE_SUPABASE_PUBLISHABLE_KEY).
          </p>
        )}
      </div>
    </main>
  )
}
