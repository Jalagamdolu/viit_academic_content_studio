import { roleLabel, useMe } from '@/lib/me'

/** Placeholder home. Module screens arrive with their phases. */
export function HomePage() {
  const { data: me, isPending } = useMe()

  if (isPending) return <p className="text-sm text-muted-foreground">Loading your profile…</p>
  if (!me) return null

  return (
    <section className="max-w-xl space-y-3">
      <h1 className="text-xl font-semibold">Welcome, {me.full_name || me.email}</h1>
      {me.roles.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          You have no roles yet. Ask the administrator to assign one.
        </p>
      ) : (
        <ul className="list-inside list-disc text-sm">
          {me.roles.map((r) => (
            <li key={`${r.role}-${r.department_id ?? 'all'}`}>{roleLabel(r)}</li>
          ))}
        </ul>
      )}
    </section>
  )
}
