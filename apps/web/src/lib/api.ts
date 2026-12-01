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
  readonly code: string | undefined
  readonly body: unknown

  constructor(status: number, message: string, code?: string, body?: unknown) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.body = body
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

type Detail = { message?: string; code?: string } | string | undefined

function parseDetail(body: unknown): { message?: string; code?: string } {
  const detail = (body as { detail?: Detail } | null)?.detail
  if (typeof detail === 'string') return { message: detail }
  if (detail && typeof detail === 'object') return { message: detail.message, code: detail.code }
  return {}
}

/** Turn a non-2xx status + parsed body into the right error (and handle 401). */
function toError(status: number, body: unknown): ApiError {
  const { message, code } = parseDetail(body)
  if (status === 401) {
    config.onUnauthorized()
    return new ApiError(401, 'Your session has ended. Please sign in again.')
  }
  if (status === 403) return new ForbiddenError(message)
  return new ApiError(status, message ?? `Request failed (${status})`, code, body)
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
  if (!response.ok) {
    const body: unknown = await response.json().catch(() => null)
    throw toError(response.status, body)
  }
  if (response.status === 204) return undefined as T
  return (await response.json()) as T
}

export const apiGet = <T>(path: string) => apiRequest<T>(path)

/** A binary response (e.g. a watermarked PDF) as a Blob; never cached by the browser. */
export async function apiDownload(path: string): Promise<Blob> {
  const headers = new Headers({ Accept: 'application/pdf' })
  const token = await config.getAccessToken()
  if (token) headers.set('Authorization', `Bearer ${token}`)
  const response = await config.fetchImpl(`${config.baseUrl}${path}`, { headers, cache: 'no-store' })
  if (!response.ok) {
    const body: unknown = await response.json().catch(() => null)
    throw toError(response.status, body)
  }
  return await response.blob()
}

export const apiSend = <T>(method: 'POST' | 'PUT' | 'PATCH' | 'DELETE', path: string, body?: unknown) =>
  apiRequest<T>(path, { method, body: body === undefined ? undefined : JSON.stringify(body) })

/** RFC 6266/5987 header so non-English filenames (Telugu, Hindi, ...) survive. */
export function contentDisposition(filename: string): string {
  const encoded = encodeURIComponent(filename.normalize('NFC')).replace(
    /['()*]/g,
    (c) => `%${c.charCodeAt(0).toString(16).toUpperCase()}`,
  )
  return `attachment; filename*=UTF-8''${encoded}`
}

function parseJson(text: string): unknown {
  try {
    return JSON.parse(text)
  } catch {
    return null
  }
}

/** Upload a file as the raw request body, reporting progress (0-100). */
export async function apiUpload<T>(
  path: string,
  file: File,
  onProgress: (percent: number) => void,
): Promise<{ status: number; body: T }> {
  const token = await config.getAccessToken()
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('POST', `${config.baseUrl}${path}`)
    xhr.setRequestHeader('Accept', 'application/json')
    xhr.setRequestHeader('Content-Type', file.type || 'application/octet-stream')
    xhr.setRequestHeader('Content-Disposition', contentDisposition(file.name))
    if (token) xhr.setRequestHeader('Authorization', `Bearer ${token}`)
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) onProgress(Math.round((e.loaded / e.total) * 100))
    }
    xhr.onload = () => {
      const body = parseJson(xhr.responseText)
      if (xhr.status >= 200 && xhr.status < 300) resolve({ status: xhr.status, body: body as T })
      else reject(toError(xhr.status, body))
    }
    xhr.onerror = () => reject(new ApiError(0, 'The upload failed. Check your connection.'))
    xhr.send(file)
  })
}
