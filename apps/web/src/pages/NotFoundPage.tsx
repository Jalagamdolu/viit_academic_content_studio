import { Link } from 'react-router'

export function NotFoundPage() {
  return (
    <main className="flex min-h-screen flex-col items-center justify-center gap-2 p-6">
      <h1 className="text-lg font-semibold">Page not found</h1>
      <Link className="text-sm underline" to="/login">
        Back to sign in
      </Link>
    </main>
  )
}
