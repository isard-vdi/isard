import type { APIRequestContext, PlaywrightWorkerArgs } from '@playwright/test'
import type { Account } from './accounts'
import { createClient, createConfig, type Client } from '../../src/gen/oas/apiv4/client'
import { setUserLanguage } from '../../src/gen/oas/apiv4/sdk.gen'

interface Cookie {
  name: string
  value: string
  domain: string
  path: string
}

export class ApiError extends Error {
  constructor(
    readonly method: string,
    readonly path: string,
    readonly status: number,
    readonly body: unknown
  ) {
    super(`${method} ${path} answered ${status}: ${JSON.stringify(body)}`)
  }
}

/** Runs a generated client call: the status is 200 on success, or one of the accepted failures. */
export async function outcome(
  call: PromiseLike<{ data?: unknown }>,
  accept: number[] = []
): Promise<{ status: number; body: unknown }> {
  try {
    return { status: 200, body: (await call).data }
  } catch (error) {
    if (error instanceof ApiError && accept.includes(error.status)) {
      return { status: error.status, body: error.body }
    }
    throw error
  }
}

/** One logged-in session of a seeded account. A user has one session, so log in once per test. */
export class ApiSession {
  private constructor(
    readonly account: Account,
    readonly userId: string,
    readonly cookies: Cookie[],
    private readonly token: string,
    private readonly context: APIRequestContext,
    private readonly baseURL: string
  ) {}

  static async login(
    playwright: PlaywrightWorkerArgs['playwright'],
    baseURL: string,
    account: Account
  ): Promise<ApiSession> {
    const context = await playwright.request.newContext({ baseURL, ignoreHTTPSErrors: true })
    const response = await context.post('/authentication/login?category_id=default&provider=form', {
      multipart: { username: account.username, password: account.password }
    })
    if (!response.ok()) {
      throw new Error(`Login of ${account.username} answered ${response.status()}`)
    }
    const cookies = (await context.storageState()).cookies
    const token = cookies.find((cookie) => cookie.name === 'authorization')?.value
    if (!token) throw new Error(`Login of ${account.username} set no authorization cookie`)
    const payload = JSON.parse(Buffer.from(token.split('.')[1] ?? '', 'base64url').toString()) as {
      sub?: string
      data?: { user_id?: string }
    }
    const userId = payload.data?.user_id ?? payload.sub
    if (!userId) throw new Error(`The token of ${account.username} carries no user id`)
    const session = new ApiSession(account, userId, cookies, token, context, baseURL)
    // the app applies the account's saved language over the browser's, and the specs read English
    await setUserLanguage({ client: session.sdk, body: { lang: 'en' } })
    return session
  }

  async request(
    method: 'GET' | 'POST' | 'PUT' | 'DELETE',
    path: string,
    body?: unknown,
    accept: number[] = []
  ): Promise<{ status: number; body: unknown }> {
    const response = await this.context.fetch(`/api/v4${path}`, {
      method,
      headers: { Authorization: `Bearer ${this.token}` },
      data: body === undefined ? undefined : (body as object)
    })
    const text = await response.text()
    const parsed: unknown = text ? (JSON.parse(text) as unknown) : null
    if (!response.ok() && !accept.includes(response.status())) {
      throw new ApiError(method, path, response.status(), parsed)
    }
    return { status: response.status(), body: parsed }
  }

  private generated?: Client

  /** The generated apiv4 client, sending its requests as this session and throwing an ApiError on failure. */
  get sdk(): Client {
    this.generated ??= createClient(
      createConfig({
        baseUrl: this.baseURL,
        throwOnError: true,
        headers: { Authorization: `Bearer ${this.token}` },
        fetch: async (input) => {
          const request = input as Request
          const body = await request.text()
          const headers: Record<string, string> = {}
          request.headers.forEach((value, name) => (headers[name] = value))
          const response = await this.context.fetch(request.url, {
            method: request.method,
            headers,
            data: body || undefined
          })
          const text = await response.text()
          if (!response.ok()) {
            const path = new URL(request.url).pathname
            throw new ApiError(
              request.method,
              path,
              response.status(),
              text ? JSON.parse(text) : null
            )
          }
          return new Response(response.status() === 204 ? null : text, {
            status: response.status(),
            headers: { 'Content-Type': 'application/json' }
          })
        }
      })
    )
    return this.generated
  }

  async dispose(): Promise<void> {
    await this.context.dispose()
  }
}
