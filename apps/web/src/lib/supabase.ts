import { createClient, type SupabaseClient } from '@supabase/supabase-js'

/**
 * Supabase client for Auth only. The Data API is OFF: never query tables from here.
 * Returns null until VITE_SUPABASE_URL / VITE_SUPABASE_PUBLISHABLE_KEY are configured.
 */
let client: SupabaseClient | null = null

export function getSupabase(): SupabaseClient | null {
  const url = import.meta.env.VITE_SUPABASE_URL as string | undefined
  const key = import.meta.env.VITE_SUPABASE_PUBLISHABLE_KEY as string | undefined
  if (!url || !key) return null
  client ??= createClient(url, key, {
    auth: { persistSession: true, autoRefreshToken: true, detectSessionInUrl: true },
  })
  return client
}

/** Google sign-in is configured for production only. TODO(VIIT) #6: Workspace domain + OAuth client. */
export const googleSignInEnabled = import.meta.env.VITE_ENABLE_GOOGLE_SIGNIN === 'true'
