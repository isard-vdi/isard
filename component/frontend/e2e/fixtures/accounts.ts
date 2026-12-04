import process from 'node:process'

export type Role = 'user' | 'advanced' | 'manager' | 'admin'

export interface Account {
  username: string
  password: string
  category: string
  role: Role
}

// Seeded by `make seed-test-db` as <role>_e2e_01..15 for each role.
export const ACCOUNT_POOL_SIZE = 15

const password = process.env.E2E_USER_PASSWORD ?? 'IsardTest1!'

export function accountFor(parallelIndex: number, role: Role = 'user'): Account {
  if (parallelIndex < 0 || parallelIndex >= ACCOUNT_POOL_SIZE) {
    throw new Error(`No seeded account for parallel index ${parallelIndex}`)
  }
  const number = String(parallelIndex + 1).padStart(2, '0')
  return { username: `${role}_e2e_${number}`, password, category: 'default', role }
}
