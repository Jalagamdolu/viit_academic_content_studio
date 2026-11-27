import type { Session } from '@supabase/supabase-js'
import { useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'

import { AuthContext, type AuthState } from '@/auth/context'
import { configureApi } from '@/lib/api'
import { getSupabase, googleSignInEnabled } from '@/lib/supabase'

export function AuthProvider({ children }: { children: ReactNode }) {
  const supabase = getSupabase()
  const queryClient = useQueryClient()
  const [session, setSession] = useState<Session | null>(null)
  const [loading, setLoading] = useState(supabase !== null)

  useEffect(() => {
    if (!supabase) return
    let active = true
    void supabase.auth.getSession().then(({ data }) => {
      if (!active) return
      setSession(data.session)
      setLoading(false)
    })
    const { data } = supabase.auth.onAuthStateChange((_event, next) => {
      setSession(next)
      if (!next) queryClient.clear()
    })
    return () => {
      active = false
      data.subscription.unsubscribe()
    }
  }, [supabase, queryClient])

  const signOut = useCallback(async () => {
    queryClient.clear()
    setSession(null)
    if (supabase) await supabase.auth.signOut()
  }, [supabase, queryClient])

  useEffect(() => {
    configureApi({
      getAccessToken: async () => {
        if (!supabase) return null
        const { data } = await supabase.auth.getSession()
        return data.session?.access_token ?? null
      },
      onUnauthorized: () => {
        void signOut()
      },
    })
  }, [supabase, signOut])

  const value = useMemo<AuthState>(
    () => ({
      configured: supabase !== null,
      loading,
      session,
      googleEnabled: googleSignInEnabled,
      signInWithPassword: async (email, password) => {
        if (!supabase) return 'Sign-in is not configured.'
        const { error } = await supabase.auth.signInWithPassword({ email, password })
        return error ? 'Email or password is incorrect.' : null
      },
      signInWithGoogle: async () => {
        if (!supabase) return
        // TODO(VIIT) #6: add `hd` (hosted domain) once the Workspace domain is confirmed.
        await supabase.auth.signInWithOAuth({
          provider: 'google',
          options: { redirectTo: window.location.origin },
        })
      },
      signOut,
    }),
    [supabase, loading, session, signOut],
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}
