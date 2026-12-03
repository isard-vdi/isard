# Frontend end-to-end tests

Playwright tests for the Vue 3 frontend, written in TypeScript. They run against a deployed
IsardVDI stack serving the production bundle, never against `vite dev`.

## Running

From the repository root, on a host running the stack, `make test-e2e-frontend` seeds the test
database, type-checks and runs every test in the pinned Playwright image. Narrow it with
`E2E_ARGS='tests/login'`.

From `component/frontend`, with a local browser (`bunx playwright install chromium` once):

```bash
E2E_BASE_URL=https://localhost bun run test:e2e
bun run type-check:e2e                           # Playwright does not type-check tests
```

| Variable            | Default                  | Meaning                                             |
| ------------------- | ------------------------ | --------------------------------------------------- |
| `E2E_BASE_URL`      | `https://localhost`      | Stack under test                                    |
| `E2E_WORKERS`       | `4`                      | Parallel workers, 1 to 15 (one seeded account each) |
| `E2E_USER_PASSWORD` | the test seed's password | Password of the seeded `user_e2e_NN` accounts       |
| `CI`                | unset                    | Retries, `forbidOnly`, junit report                 |

The database must be seeded with `make seed-test-db` from the repository root. The seeded
authentication config points at the test LDAP container `isard-authentication-test-ldap`, which a
stack built with `USAGE=test` includes; without it a wrong password answers 500, not 401.

## Layout

```
e2e/
  fixtures/index.ts     test and expect for every spec
  fixtures/accounts.ts  seeded accounts, one per parallel worker
  specs/<area>.md       numbered scenarios of an area
  tests/<area>/*.spec.ts
```

## Rules

- **Import `test` and `expect` from `fixtures`**, never from `@playwright/test`. The fixture gives
  each worker its own seeded account (`account`) and opens the Vue 3 frontend after login.
- **One area, one scenario document.** Write `specs/<area>.md` with numbered scenarios first, and
  name each `test()` after the scenario it covers (`'3. empty form shows required fields'`).
- **Locate by role and label**: `getByRole`, `getByLabel`, then `getByText`. `getByTestId` only when
  the element has no accessible name, adding the `data-testid` to the `.vue` file in the same
  change. No CSS or XPath selectors.
- **Only web-first assertions** (`await expect(locator).toBeVisible()`, `toHaveURL`, `toHaveText`,
  `expect.poll`). `page.waitForTimeout` and `waitForLoadState('networkidle')` are forbidden: the
  socket.io connection keeps the network busy, and a fixed wait hides the missing signal.
- **Every test creates and removes its own data.** Read seeded rows, never change them.
- **One session per user.** The product revokes a user's previous session at each login, so a test
  only logs in as its worker's `account`. A test that needs a second identity uses a dedicated
  account, never the same one in another browser context.
- **Do not skip or loosen an assertion to make a test pass.** If the product is wrong, report it.
- Floating promises are a lint error here: `bun run lint` checks `e2e/` with type information.
