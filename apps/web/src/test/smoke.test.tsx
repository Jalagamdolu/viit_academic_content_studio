import { renderToString } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { LoginPage } from '@/pages/LoginPage'

describe('LoginPage', () => {
  it('renders the placeholder sign-in', () => {
    const html = renderToString(<LoginPage />)
    expect(html).toContain('VIIT Academic Content Studio')
    expect(html).toContain('Sign in with your VIIT Google account')
  })
})
