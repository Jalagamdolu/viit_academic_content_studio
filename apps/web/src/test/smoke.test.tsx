import { renderToString } from 'react-dom/server'
import { MemoryRouter } from 'react-router'
import { describe, expect, it } from 'vitest'

import { LoginPage } from '@/pages/LoginPage'

describe('LoginPage', () => {
  it('renders the email sign-in form', () => {
    const html = renderToString(
      <MemoryRouter>
        <LoginPage />
      </MemoryRouter>,
    )
    expect(html).toContain('VIIT Academic Content Studio')
    expect(html).toContain('type="email"')
    expect(html).toContain('type="password"')
    // Google sign-in stays hidden until enabled for production (TODO(VIIT) #6)
    expect(html).not.toContain('Google')
  })
})
