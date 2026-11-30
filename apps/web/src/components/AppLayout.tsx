import { Link, Outlet } from 'react-router'

import { useAuth } from '@/auth/context'
import { ErrorNotice } from '@/components/ErrorNotice'
import { Button } from '@/components/ui/button'
import { roleLabel, useMe } from '@/lib/me'

/** Shell for signed-in pages: who is signed in, their roles, and sign-out. */
export function AppLayout() {
  const { signOut, session } = useAuth()
  const me = useMe()

  return (
    <div className="min-h-screen">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-border px-6 py-3">
        <nav className="flex items-center gap-4">
          <Link to="/" className="font-semibold">
            VIIT Academic Content Studio
          </Link>
          <Link to="/offerings" className="text-sm underline-offset-4 hover:underline">
            Offerings
          </Link>
          {me.data?.roles.some((r) => r.role === 'admin') && (
            <>
              <Link to="/admin/templates" className="text-sm underline-offset-4 hover:underline">
                Templates
              </Link>
              <Link to="/admin/jobs" className="text-sm underline-offset-4 hover:underline">
                Stopped jobs
              </Link>
            </>
          )}
        </nav>
        <div className="flex flex-wrap items-center gap-3 text-sm">
          <span>
            {me.data?.full_name || me.data?.email || session?.user.email}
          </span>
          {me.data?.roles.map((r) => (
            <span
              key={`${r.role}-${r.department_id ?? 'all'}`}
              className="rounded-md border border-border px-2 py-0.5 text-xs"
            >
              {roleLabel(r)}
            </span>
          ))}
          <Button variant="outline" size="sm" onClick={() => void signOut()}>
            Sign out
          </Button>
        </div>
      </header>
      <main className="p-6">
        {me.error ? <ErrorNotice error={me.error} /> : <Outlet />}
      </main>
    </div>
  )
}
