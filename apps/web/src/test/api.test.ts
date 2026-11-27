import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError, ForbiddenError, apiGet, configureApi } from '@/lib/api'

function respond(status: number, body?: unknown): Response {
  return new Response(body === undefined ? null : JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('api client', () => {
  const onUnauthorized = vi.fn()
  const fetchImpl = vi.fn<typeof fetch>()

  beforeEach(() => {
    onUnauthorized.mockReset()
    fetchImpl.mockReset()
    configureApi({ getAccessToken: async () => 'token-123', onUnauthorized, fetchImpl })
  })

  it('sends the bearer token to /api and returns JSON', async () => {
    fetchImpl.mockResolvedValue(respond(200, { id: 'u1' }))
    await expect(apiGet('/me')).resolves.toEqual({ id: 'u1' })
    const [url, init] = fetchImpl.mock.calls[0]
    expect(url).toBe('/api/me')
    expect(new Headers(init?.headers).get('Authorization')).toBe('Bearer token-123')
  })

  it('omits the header when signed out', async () => {
    configureApi({ getAccessToken: async () => null })
    fetchImpl.mockResolvedValue(respond(200, []))
    await apiGet('/departments')
    expect(new Headers(fetchImpl.mock.calls[0][1]?.headers).has('Authorization')).toBe(false)
  })

  it('401 signs the user out and rejects', async () => {
    fetchImpl.mockResolvedValue(respond(401, { detail: 'Invalid or expired token' }))
    await expect(apiGet('/me')).rejects.toMatchObject({ status: 401 })
    expect(onUnauthorized).toHaveBeenCalledOnce()
  })

  it('403 rejects with ForbiddenError and keeps the session', async () => {
    fetchImpl.mockResolvedValue(respond(403, { detail: 'This account is inactive' }))
    const error = await apiGet('/me').catch((e: unknown) => e)
    expect(error).toBeInstanceOf(ForbiddenError)
    expect((error as ForbiddenError).message).toBe('This account is inactive')
    expect(onUnauthorized).not.toHaveBeenCalled()
  })

  it('other errors carry the status', async () => {
    fetchImpl.mockResolvedValue(respond(409, { detail: 'Already exists' }))
    const error = await apiGet('/departments').catch((e: unknown) => e)
    expect(error).toBeInstanceOf(ApiError)
    expect((error as ApiError).status).toBe(409)
  })
})
