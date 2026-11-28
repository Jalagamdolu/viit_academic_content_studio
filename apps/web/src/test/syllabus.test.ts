import { describe, expect, it, vi } from 'vitest'

import { ApiError, apiSend, configureApi } from '@/lib/api'
import { FINISHED, issuesByPath, type Report } from '@/lib/syllabus'

describe('issuesByPath', () => {
  it('groups validation issues by the row they point at', () => {
    const report: Report = {
      rules_version: 'syllabus-rules-v1',
      passed: false,
      issues: [
        { code: 'TOPIC_HOURS_MISSING', severity: 'error', message: 'a', path: 'units[0].topics[1]' },
        { code: 'UNIT_HOURS_MISMATCH', severity: 'error', message: 'b', path: 'units[0]' },
        { code: 'TOTAL_HOURS_NOT_PRINTED', severity: 'warning', message: 'c', path: 'printed_total_hours' },
        { code: 'TOPIC_TITLE_MISSING', severity: 'error', message: 'd', path: 'units[0].topics[1]' },
      ],
    }
    const map = issuesByPath(report)
    expect(map.get('units[0].topics[1]')?.map((i) => i.code)).toEqual(['TOPIC_HOURS_MISSING', 'TOPIC_TITLE_MISSING'])
    expect(map.get('units[0]')).toHaveLength(1)
    expect(map.get('units[1]')).toBeUndefined()
    expect(issuesByPath(null).size).toBe(0)
  })
})

describe('structured API errors', () => {
  it('exposes the server error code and body (e.g. confirm refused by the rules)', async () => {
    const detail = { code: 'VALIDATION_FAILED', message: 'Fix the errors before confirming.', report: { passed: false } }
    configureApi({
      getAccessToken: async () => 't',
      fetchImpl: vi.fn<typeof fetch>().mockResolvedValue(
        new Response(JSON.stringify({ detail }), { status: 422, headers: { 'Content-Type': 'application/json' } }),
      ),
    })
    const error = await apiSend('POST', '/syllabus-versions/x/confirm').catch((e: unknown) => e)
    expect(error).toBeInstanceOf(ApiError)
    expect((error as ApiError).code).toBe('VALIDATION_FAILED')
    expect((error as ApiError).message).toBe('Fix the errors before confirming.')
  })

  it('treats finished job states as final (polling stops)', () => {
    expect(FINISHED).toEqual(['done', 'needs_attention', 'failed', 'cancelled'])
  })
})

describe('contentDisposition', () => {
  it('encodes non-English filenames per RFC 5987', async () => {
    const { contentDisposition } = await import('@/lib/api')
    const header = contentDisposition("సిలబస్ (R23)'s.pdf")
    expect(header.startsWith("attachment; filename*=UTF-8''")).toBe(true)
    const encoded = header.split("''")[1]
    expect(encoded).not.toMatch(/[()' ]/)
    expect(decodeURIComponent(encoded)).toBe("సిలబస్ (R23)'s.pdf")
  })
})
