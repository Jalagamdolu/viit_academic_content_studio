import { createClient, type SupabaseClient } from '@supabase/supabase-js'

/**
 * Supabase client for Auth only. The Data API is OFF: never query tables from here.
 * Returns null until VITE_SUPABASE_URL / VITE_SUPABASE_ANON_KEY are configured.
 */
let client: SupabaseClient | null = null

export function getSupabase(): SupabaseClient | null {
  const url = import.meta.env.VITE_SUPABASE_URL as string | undefined
  const anonKey = import.meta.env.VITE_SUPABASE_ANON_KEY as string | undefined
  if (!url || !anonKey) return null
  client ??= createClient(url, anonKey)
  return client
}
