/**
 * Thin fetch wrapper for the FastAPI backend (the only door to the data).
 * All calls go to /api/*: Caddy (Docker) or the Vite proxy (pnpm dev) forwards them.
 * TODO(phase-2): attach the Supabase access token as a Bearer header.
 */
export async function apiGet<T>(path: string): Promise<T> {
  const response = await fetch(`/api${path}`, { headers: { Accept: 'application/json' } })
  if (!response.ok) throw new Error(`GET ${path} failed: ${response.status}`)
  return (await response.json()) as T
}
