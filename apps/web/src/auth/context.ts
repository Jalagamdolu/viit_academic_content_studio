import type { Session } from '@supabase/supabase-js'
import { createContext, useContext } from 'react'

export type AuthState = {
  /** false when VITE_SUPABASE_* are missing */
  configured: boolean
  loading: boolean
  session: Session | null
  googleEnabled: boolean
  /** Returns an error message, or null on success. */
  signInWithPassword: (email: string, password: string) => Promise<string | null>
  signInWithGoogle: () => Promise<void>
  signOut: () => Promise<void>
}

const notConfigured: AuthState = {
  configured: false,
  loading: false,
  session: null,
  googleEnabled: false,
  signInWithPassword: async () => 'Sign-in is not configured.',
  signInWithGoogle: async () => {},
  signOut: async () => {},
}

export const AuthContext = createContext<AuthState>(notConfigured)

export function useAuth(): AuthState {
  return useContext(AuthContext)
}
