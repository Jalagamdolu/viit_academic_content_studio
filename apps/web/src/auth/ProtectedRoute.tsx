import { Navigate, Outlet, useLocation } from 'react-router'

import { useAuth } from '@/auth/context'

/** Renders child routes only for signed-in users; otherwise redirects to /login. */
export function ProtectedRoute() {
  const { loading, session } = useAuth()
  const location = useLocation()

  if (loading) {
    return <p className="p-6 text-sm text-muted-foreground">Checking your session…</p>
  }
  if (!session) {
    return <Navigate to="/login" replace state={{ from: location.pathname }} />
  }
  return <Outlet />
}
