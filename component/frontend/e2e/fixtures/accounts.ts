import process from 'node:process'

export interface Account {
  username: string
  password: string
  category: string
}

// Seeded by `make seed-test-db` as user_e2e_01..15.
export const ACCOUNT_POOL_SIZE = 15

const password = process.env.E2E_USER_PASSWORD ?? 'IsardTest1!'

export function accountFor(parallelIndex: number): Account {
  if (parallelIndex < 0 || parallelIndex >= ACCOUNT_POOL_SIZE) {
    throw new Error(`No seeded account for parallel index ${parallelIndex}`)
  }
  const number = String(parallelIndex + 1).padStart(2, '0')
  return { username: `user_e2e_${number}`, password, category: 'default' }
}
