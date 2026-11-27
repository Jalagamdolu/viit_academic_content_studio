/**
 * Fetch wrapper for the FastAPI backend (the only door to the data).
 * All calls go to /api/*: Caddy (Docker) or the Vite proxy (pnpm dev) forwards them.
 *
 * - Sends the Supabase access token as a Bearer header.
 * - 401: calls the registered onUnauthorized handler (sign out + go to /login).
 * - 403: throws ForbiddenError so screens can show a "not allowed" message.
 */

export class ApiError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

export class ForbiddenError extends ApiError {
  constructor(message = 'You are not allowed to do this.') {
    super(403, message)
    this.name = 'ForbiddenError'
  }
}

type ApiConfig = {
  baseUrl: string
  getAccessToken: () => Promise<string | null>
  onUnauthorized: () => void
  fetchImpl: typeof fetch
}

const config: ApiConfig = {
  baseUrl: '/api',
  getAccessToken: async () => null,
  onUnauthorized: () => {},
  fetchImpl: (...args) => fetch(...args),
}

export function configureApi(overrides: Partial<ApiConfig>): void {
  Object.assign(config, overrides)
}

async function detailOf(response: Response): Promise<string | undefined> {
  try {
    const body = (await response.json()) as { detail?: unknown }
    return typeof body.detail === 'string' ? body.detail : undefined
  } catch {
    return undefined
  }
}

export async function apiRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers)
  headers.set('Accept', 'application/json')
  if (init.body !== undefined && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }
  const token = await config.getAccessToken()
  if (token) headers.set('Authorization', `Bearer ${token}`)

  const response = await config.fetchImpl(`${config.baseUrl}${path}`, { ...init, headers })

  if (response.status === 401) {
    config.onUnauthorized()
    throw new ApiError(401, 'Your session has ended. Please sign in again.')
  }
  if (response.status === 403) {
    throw new ForbiddenError((await detailOf(response)) ?? undefined)
  }
  if (!response.ok) {
    throw new ApiError(response.status, (await detailOf(response)) ?? `Request failed (${response.status})`)
  }
  if (response.status === 204) return undefined as T
  return (await response.json()) as T
}

export const apiGet = <T>(path: string) => apiRequest<T>(path)
