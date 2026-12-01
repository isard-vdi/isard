# IsardVDI local login (provider form, category default)

## Application Overview

Plan for logging in to the IsardVDI web app at the configured baseURL (https://localhost, self-signed) with a local account (provider `form`, category `default`). Every scenario starts from a clean browser context (localStorage `preferredFrontend=vue3`, set by the fixtures) and only logs in as the worker's own account `user_e2e_NN` (NN = 01..15, one per parallel worker, password `IsardTest1!`).

Observed UI contract (explored with user_e2e_15):
- `/login` title: "IsardVDI - Login"; h1 heading "Login".
- A pre-existing role="alert" is ALWAYS on the login page: heading "Hello" + "This is a login notification". Never use a bare `getByRole('alert')` for the error check (strict-mode violation / wrong element). Use `getByRole('alert').filter({ hasText: 'Incorrect user or password' })`.
- Category selector: combobox showing "Select a category" (the first combobox is the language selector; click `getByText('Select a category')`). Options: "Another category", "Default", "Maintenance". Pick with `getByRole('option', { name: 'Default' })`. It is NOT preselected.
- Username field: `getByRole('textbox', { name: 'Username' })` (full accessible name "Username required"; `getByLabel('Username')` also works).
- Password field: `getByRole('textbox', { name: 'Password' })` (full accessible name "Password required"; it is exposed as a textbox role).
- Submit: `getByRole('button', { name: 'Login', exact: true })`. `exact: true` is mandatory because "Login with SAML" also matches the substring. Other buttons: "Forgot password?", "Login with SAML".
- Field validation after submitting an empty form: each field becomes `[invalid]` and gets its own sibling role="alert" with text "This field is required" (2 such alerts, plus the pre-existing Hello alert).
- Login endpoint: `POST https://localhost/authentication/login?category_id=default&provider=form`, multipart/form-data, fetch. Success returns 200 and sets cookies `authorization` and `isardvdi_session` (path `/`, not httpOnly), then the app navigates to `/frontend/desktops` (title "IsardVDI - Desktops", heading "Desktops" level 1). Page-load requests that are NOT login: `GET /authentication/providers?category_id=default`, `GET /api/v4/item/login-config`, `GET /api/v4/items/categories`, `GET /api/v4/item/login-config/default`. Match the login request with `/\/authentication\/login/`.
- Unauthenticated `GET /frontend/desktops` redirects to `https://localhost/login`.

Wrong password: the server answers `POST /authentication/login?category_id=default&provider=form` with HTTP 401 `{"error":"invalid_credentials"}`, which the frontend maps to the "Incorrect user or password" alert. This needs the stack's test LDAP directory running (`isard-authentication-test-ldap`): without it the form provider answers 500 and the UI shows "An error has ocurred".

General rules: each test uses its own fresh context (no shared state), logs in only as `user_e2e_${workerIndex+1 padded}`, never changes data, and always selects category Default before submitting.

## Test Scenarios

### 1. Successful login with correct username and password

**File:** `e2e/tests/login/successful-login.spec.ts`

**Steps:**
  1. Clean context, open `/login`. Verify heading 'Login' is visible.
    - expect: URL is https://localhost/login
    - expect: Title is 'IsardVDI - Login'
  2. Open the 'Select a category' combobox and click option 'Default'.
    - expect: Combobox now shows Default
  3. Fill getByRole('textbox', { name: 'Username' }) with the worker's account (e.g. user_e2e_15) and getByRole('textbox', { name: 'Password' }) with IsardTest1!.
    - expect: No 'This field is required' messages
  4. Start waiting for the response matching /authentication/login, then click getByRole('button', { name: 'Login', exact: true }).
    - expect: The POST /authentication/login?category_id=default&provider=form responds 200
  5. Wait for navigation.
    - expect: URL becomes https://localhost/frontend/desktops
    - expect: Title is 'IsardVDI - Desktops'
    - expect: getByRole('heading', { name: 'Desktops' }) is visible
    - expect: Cookies `isardvdi_session` and `authorization` exist in the context

### 2. Wrong password shows an error and creates no session

**File:** `e2e/tests/login/wrong-password.spec.ts`

**Steps:**
  1. Clean context, open `/login`.
    - expect: Login form visible; the pre-existing 'Hello / This is a login notification' alert is present
  2. Select category 'Default', fill Username with the worker's account and Password with an incorrect value (e.g. WrongPass1!), click getByRole('button', { name: 'Login', exact: true }).
    - expect: POST /authentication/login?category_id=default&provider=form is sent exactly once
  3. Assert on the error alert using getByRole('alert').filter({ hasText: 'Incorrect user or password' }) (NOT a bare getByRole('alert'), because the 'Hello' notification alert is always present).
    - expect: The alert with 'Incorrect user or password' is visible
  4. Check URL and cookies.
    - expect: URL is still https://localhost/login
    - expect: context.cookies() contains neither `isardvdi_session` nor `authorization`
    - expect: 'Desktops' heading is not shown

### 3. Unauthenticated access to /frontend/desktops redirects to /login

**File:** `e2e/tests/login/unauthenticated-redirect.spec.ts`

**Steps:**
  1. In a clean context (no cookies, localStorage preferredFrontend=vue3), navigate directly to `/frontend/desktops`.
    - expect: The browser ends up at https://localhost/login (use expect(page).toHaveURL(/\/login$/))
  2. Verify the login page rendered.
    - expect: getByRole('heading', { name: 'Login' }) and the Username / Password textboxes are visible
    - expect: No `isardvdi_session` or `authorization` cookie is set
    - expect: 'Desktops' heading is not visible

### 4. Empty form submit shows required-field validation and sends no login request

**File:** `e2e/tests/login/empty-form.spec.ts`

**Steps:**
  1. Clean context, open `/login`. Register a listener (page.on('request') or page.route) that counts requests whose URL matches /\/authentication\/login/.
    - expect: Counter is 0
  2. Without typing anything (category left unselected as 'Select a category'), click getByRole('button', { name: 'Login', exact: true }).
    - expect: Username and Password textboxes are both marked invalid (aria-invalid / `[invalid]`)
    - expect: Two role='alert' elements with text 'This field is required' appear, one under each field (getByRole('alert').filter({ hasText: 'This field is required' }) has count 2)
  3. After the validation alerts are visible, re-check the request counter (no fixed wait).
    - expect: No POST to /authentication/login?category_id=default&provider=form was sent (count 0)
    - expect: URL is still https://localhost/login
    - expect: No session cookies set

### 5. Only the password empty shows validation on the password field only

**File:** `e2e/tests/login/empty-password.spec.ts`

**Steps:**
  1. Clean context, open `/login`, register a counter for requests matching /\/authentication\/login/. Select category 'Default' and fill Username with the worker's account; leave Password empty.
    - expect: Counter is 0
  2. Click getByRole('button', { name: 'Login', exact: true }).
    - expect: Password textbox is invalid and exactly one 'This field is required' alert is shown, associated with the Password field
    - expect: Username textbox is not invalid
    - expect: No login request is sent (count 0); URL still https://localhost/login
