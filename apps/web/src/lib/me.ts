import { useQuery } from '@tanstack/react-query'

import { apiGet } from '@/lib/api'

export type Role = 'faculty' | 'hod' | 'iqac' | 'admin'

export type Me = {
  id: string
  email: string
  full_name: string
  roles: { role: Role; department_id: string | null; department_code: string | null }[]
}

export const ROLE_LABELS: Record<Role, string> = {
  faculty: 'Faculty',
  hod: 'Head of Department',
  iqac: 'IQAC',
  admin: 'Administrator',
}

export function roleLabel(r: Me['roles'][number]): string {
  return r.department_code ? `${ROLE_LABELS[r.role]} · ${r.department_code}` : ROLE_LABELS[r.role]
}

export function useMe() {
  return useQuery({ queryKey: ['me'], queryFn: () => apiGet<Me>('/me'), retry: false })
}
