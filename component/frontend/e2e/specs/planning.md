# Planning page

Scenarios of `/frontend/planning`, where an administrator decides which profile each GPU card offers,
and when. They are the contract of `tests/planning/*.spec.ts`.

## Scope

Covered:

- the timeline: card rows, plan bars, time scales, date navigation, and the access and error states;
- creating a plan with the New plan button, by drawing on a row, or by clicking an empty cell;
- deleting a plan;
- changing a plan from its modal, or by dragging or stretching its bar.

Not covered: see the end.

## Branches

The tests land with the view. The scenarios of a feature that is not there yet are marked as expected
to fail (`test.fail()`), and the branch that brings the feature removes the mark.

| Scenarios | Pass from                        |
| --------- | -------------------------------- |
| 1–11      | `feat/8778-planning-view`        |
| 12–18     | `feat/8779-frontend-create-plan` |
| 19–21     | `feat/8780-frontend-delete-plan` |
| 22–29     | `feat/8775-frontend-edit-plan`   |

## Role and prerequisites

| Element  | Value                                                                                  |
| -------- | -------------------------------------------------------------------------------------- |
| Session  | The worker's `admin_e2e_NN`, unless a scenario names `manager_e2e_NN` or `user_e2e_NN` |
| Category | `default`. The seed gives its managers no `plannings` permission                       |
| Browser  | Desktop Chrome at 1600×900, so twenty hours fit at Hour; time zone UTC, locale en-US   |
| Clock    | Pinned to T (below), and running from there                                            |

### Clock

T is the first full hour at least one hour after the real time. Plans just before T look running or
finished to the page. The server still accepts them, because it only refuses plans that end in the
past. T stays inside the four-hour session token. A clock a week ahead, like the bookings suite's,
makes the frontend renew the token before every request.

"Tomorrow" is the day after T. Times are UTC.

### Data

Each test creates its own GPU cards through the API (`BookingWorld.gpuProfile`), each with one enabled
profile. It also creates its own plans, desktops and bookings. Names carry the test's tag:

| Item    | Value                                                                     |
| ------- | ------------------------------------------------------------------------- |
| Card    | `e2e <tag> <n>`, model `NVIDIA-L40S`: the row's label                     |
| Profile | `NVIDIA-L40S-8Q~e2e<tag>n<n>`: the title of the card's bars               |
| Plan    | `POST /api/v4/item/reservables-planner`, at times relative to T           |
| Booking | an admin desktop with the profile, booked with `POST /item/booking/event` |

An administrator sees every card, including the seeded ones and those of other workers. Every assertion
is therefore scoped to the test's own row or bar.

### How the page reads

- A row shows the card's name, then its brand and model.
- A bar is a button named `<profile>, <range>`. The range reads `Dec 5, 10:00 AM – 12:00 PM` within a
  day, and `Dec 5 10:00 AM – Dec 6 08:00 AM` across days. The year shows when it is not the current
  one. The bar's text also gives `<n> units`.
- The planner stores a plan's end one second before a five-minute mark (`11:59:59`). The page shows
  the end on the mark.
- The time scales are Hour (one column per hour, 44 px wide), Day (one per day, the default), Week
  and Month. A drag snaps to 15 minutes at Hour, and to whole days at the other scales.

## Viewing (`feat/8778-planning-view`)

### 1. An administrator reaches the page from the sidebar

- **When** they open Bookings → Planning in the sidebar, from the desktops list.
- **Then** the URL is `/frontend/planning`.
- The header reads "Planning" and "Choose which profile each GPU card offers, and when".
- The "GPU planning" region shows, with Today, the date dropdowns, and Day pressed in the "Time scale"
  group.

### 2. Each card is a row, and each plan a bar with its profile, dates and units

- **Given** card A with plans T+1h → T+3h and T+26h → T+30h, and card B with no plans.
- **Then** row A shows A's name and "NVIDIA L40S".
- Row A holds two bars, named after the profile and each range. Each bar shows the units the API
  reports for its plan.
- Hovering a bar shows a tooltip with its profile, its range and its units.
- Row B shows, with no bar.

### 3. A finished plan is greyed out; running and upcoming plans are not

- **Given** card A with these plans:
  - T−50m → T−30m (finished);
  - T−20m → T+2h (running);
  - T+3h → T+5h (upcoming).
- **Then** the finished bar is drawn muted (`data-variant="muted"`), and the other two in the default
  colour.

### 4. The time scale sets the columns and the date dropdowns

- **Given** card A with a plan T+1h → T+3h.
- **When** they press Hour, Week and Month in turn.
- **Then** the pressed option follows each press.
- The dropdowns are:
  - Day, Month and Year at Hour;
  - Month and Year at Day and Week;
  - only Year at Month.
- The plan's bar stays on row A at every scale.

### 5. The date dropdowns and Today move the view

- **Given** card A with a plan on the 10th of the month two months after T, 10:00 → 14:00.
- **When** at Day, they pick the plan's month and year, then press Today.
- **Then** the bar is off screen at first, and on screen after the pick.
- After Today, the bar is off screen again, and the now line is back on screen.

### 6. A plan outside the loaded dates is fetched when the view reaches it

- **Given** card A with a plan on the 20th of the month after T, 10:00 → 12:00. That is always more
  than ten days ahead.
- **When** at Hour, which loads ten days each way, they pick the plan's year, month and day.
- **Then** there is no bar at first.
- After the pick, the page asks for A's plans over a window that holds the plan, and the bar shows on
  screen.

### 7. A manager without the plannings permission is sent to the access denied page

- **Given** the worker's manager. The `default` category doesn't give managers the `plannings`
  permission.
- **When** they open `/frontend/planning`.
- **Then** the card list answers 403.
- The URL ends in `/error/403`, and "Access Denied" shows. The app sends every 403 and 500 to its
  error page, so the page's own "You can't manage plans" state does not show.

### 8. A user is sent to the access denied page

- **When** the worker's user opens `/frontend/planning`.
- **Then** the URL ends in `/error/403`, and "Access Denied" shows.

### 9. The card list fails to load: the page says so and retries (stubbed)

- **Given** the browser fails `GET /api/v4/items/reservables/gpus` as a connection error. A 403 or
  500 would take the app to its error page instead.
- **Then** "Error loading data" shows, with Retry.
- Retry asks again.
- Once the stub is gone, Retry shows the timeline.

### 10. There are no GPU cards (stubbed)

- **Given** the browser answers the card list with `{"items": []}`.
- **Then** "No GPU cards" shows, with "There are no GPU cards you can plan yet.", the empty-state
  illustration, and no timeline.

### 11. The plans fail to load: the rows stay, with an error and Retry (stubbed)

- **Given** card A with a plan T+1h → T+3h.
- The browser fails every `GET /api/v4/items/planning/…` as a connection error.
- **Then** the rows show, with "Error loading data" and Retry above them.
- Once the stub is gone, Retry brings A's bar.

## Creating (`feat/8779-frontend-create-plan`)

### 12. New plan creates a plan from the modal

- **Given** card A with no plans.
- **When** they press New plan, the last control of the toolbar after the time scale.
- **Then** the "New plan" modal opens with no card picked.
- The start is T+5m (the next five-minute mark at least a minute ahead), and the end is an hour later.
- **When** they pick card A, set tomorrow 10:00 → 12:00, and press Create plan.
- **Then** the profile is filled with A's only profile once A is picked.
- The page sends `POST /api/v4/item/planning` with
  `{item_type: "gpus", item_id: <A>, subitem_id: <profile>, start, end}`.
- "Plan created" shows, the modal closes, and the bar shows on row A.
- The API returns one plan on A, 10:00:00 → 11:59:59.

### 13. Drawing a range on an empty part of a row opens the modal with it

- **When** at Hour, they drag across row A from T+2h to T+4h.
- **Then** the modal opens with card A, its profile, and T+2h → T+4h.
- Create plan draws the bar there, and the API has the plan.

### 14. Clicking an empty day opens the modal for that day

- **When** at Day, they click row A on tomorrow's column.
- **Then** the modal opens with card A, its profile, and tomorrow 00:00 → the day after 00:00.

### 15. A range drawn in the past moves to the next free time, with a warning

- **When** at Hour, they drag across row A from T−3h to T−1h.
- **Then** the modal starts at T+5m and keeps the two hours drawn. It always keeps at least one hour.
- The modal says "The time you picked has already passed, so the plan now starts at the next available
  time. Check the dates before creating it."
- Create plan creates the plan at those times.

### 16. Invalid dates are refused in the modal, without a request

- **When** in the New plan modal, they try four drafts in turn:
  1. card A with the end before the start;
  2. card A with a 3-minute plan;
  3. card A with a start before T;
  4. no card or profile.
- **Then** the modal answers each one:
  1. "The end must be after the start."
  2. "A plan must last at least 5 minutes."
  3. "A plan can't start in the past."
  4. "The field GPU card is required" and "The field Profile is required".
- No `POST` is sent, and the modal stays open.

### 17. A plan that overlaps another on the same card is refused before it is sent

- **Given** card A with a plan tomorrow 10:00 → 12:00.
- **When** they create one on A, tomorrow 11:00 → 13:00.
- **Then** the modal says "Another plan already uses this GPU card at that time."
- No `POST` is sent.

### 18. A refusal from the API shows in the modal

- **Given** the page is open on card A.
- A plan tomorrow 10:00 → 12:00 is then created on A through the API. The page doesn't learn about it,
  because plan socket events don't refresh this page.
- **When** they create one on A, tomorrow 11:00 → 13:00.
- **Then** the `POST` answers 409, and the modal shows "Another plan already uses this GPU card at that
  time." and stays open.
- A still has only the plan created through the API.

## Deleting (`feat/8780-frontend-delete-plan`)

### 19. Clicking a plan opens it, and Delete asks before removing it

- **Given** card A with a plan tomorrow 10:00 → 12:00 and no bookings.
- **When** they click its bar.
- **Then** the "Plan" modal opens, described with A's name, and shows A, the profile and the dates.
- **When** they press Delete.
- **Then** the same modal turns into "Delete this plan?", with an alert saying "It has no bookings.". No
  second modal opens.
- **When** they press Back.
- **Then** the modal shows the plan again, and the plan stays.
- **When** they press Delete, then Delete plan.
- **Then** the page sends `DELETE /api/v4/item/planning/<id>`.
- "Plan deleted" shows, the modal closes, and the bar is gone.
- The API no longer returns the plan.

### 20. Deleting a plan with bookings lists the bookings it cancels

- **Given** card A with a plan tomorrow 08:00 → 16:00, holding the bookings "Early" (09:00 → 10:00) and
  "Late" (14:00 → 15:00) of an admin desktop.
- **When** they open it and press Delete.
- **Then** the modal shows "Bookings in this plan: 2" first. The delete step says "Its 2 bookings will be
  cancelled." in an alert, above a table of both bookings with their user, category, title, units, start
  and end.
- **When** they search for "Late".
- **Then** only that booking stays in the table.
- **When** they press Delete plan.
- **Then** the API has neither the plan nor its bookings.

### 21. A plan opens from the keyboard

- **Given** card A with a plan tomorrow 10:00 → 12:00.
- **When** they focus its bar and press Enter.
- **Then** the "Plan" modal opens for it.

## Changing (`feat/8775-frontend-edit-plan`)

### 22. Changing the dates in the modal asks first, then moves the plan

- **Given** card A with a plan tomorrow 10:00 → 12:00.
- **When** they open it, set the end to 14:00, and press Save.
- **Then** the same modal turns into "Change this plan?". It says "The plan will run from <tomorrow>,
  10:00 AM to <tomorrow>, 2:00 PM.", with an alert saying "No bookings are affected.". The dates read
  like `Dec 5, 2026`. No second modal opens.
- **When** they press Change plan.
- **Then** the page sends `PUT /api/v4/item/reservables-planner/<id>/<start>/<end>`.
- "Plan updated" shows, the modal closes, and the bar shows the new range.
- The API returns 10:00:00 → 13:59:59.

### 23. Dragging a bar opens the change step: closing it puts the plan back

- **Given** card A with a plan T+2h → T+4h, at Hour.
- **When** they drag the bar two hours to the right.
- **Then** the plan modal opens on "Change this plan?", the same step that Save shows. It says the plan
  will run T+4h → T+6h, with an alert saying "No bookings are affected.". No other modal opens.
- **When** they press Back.
- **Then** the modal shows the plan's form with the dragged dates, T+4h → T+6h.
- **When** they close the modal.
- **Then** the bar is back at T+2h → T+4h, and no `PUT` was sent.
- **When** they drag it again and press Change plan.
- **Then** the bar and the API show T+4h → T+6h.

### 24. Stretching either edge resizes the plan after confirming

- **Given** card A with a plan T+3h → T+5h, at Hour.
- **When** they drag the end edge an hour to the right and confirm.
- **Then** the plan runs T+3h → T+6h, on the bar and in the API.
- **When** they drag the start edge an hour to the left and confirm.
- **Then** the plan runs T+2h → T+6h, on the bar and in the API.

### 25. A dragged bar stays in its row

- **Given** card A with a plan T+2h → T+4h, at Hour.
- **When** they drag the bar down onto the row below and an hour to the right, then confirm.
- **Then** the plan stays on card A, at T+3h → T+5h.

### 26. A change onto another plan, or into the past, is refused

- **Given** card A with plans P at T+2h → T+4h and Q at T+5h → T+7h, at Hour.
- **When** they drag P two hours to the right, onto Q.
- **Then** a warning says "Another plan already uses this GPU card at that time.".
- **When** they drag P's start edge to T−1h.
- **Then** a warning says "A plan can't start in the past.".
- Throughout, no modal opens, P stays at T+2h → T+4h, and no `PUT` is sent.

### 27. A started plan only lets its end change

- **Given** card A with a plan T−20m → T+2h.
- **Then** the bar has no start edge, and doesn't move when dragged.
- Its modal says "This plan has already started, so only its end can change.", and the start date and
  time are disabled.
- **When** they set the end to T+3h, press Save, and confirm.
- **Then** the API returns T−20m → T+3h−1s.

### 28. A finished plan can only be deleted

- **Given** card A with a plan T−50m → T−30m.
- **Then** dragging the bar does nothing.
- Its modal says "This plan has finished, so it can only be deleted.". Every field is disabled, there
  is no Save button, and Delete works.

### 29. Shortening a plan with bookings says which ones will be cancelled

- **Given** card A with a plan tomorrow 08:00 → 16:00, holding an admin desktop's bookings
  09:00 → 10:00 and 14:00 → 15:00.
- **When** they set the end to 12:00 and press Save.
- **Then** the change step says "1 booking falls outside the new dates and will be cancelled." in an
  alert, above a table that lists the 14:00 booking and not the 09:00 one.
- **When** they press Change plan.
- **Then** "Plan updated. 1 booking was cancelled." shows.
- The API keeps the 09:00 booking and drops the 14:00 one.

## Cleanup

- The test's world removes what the test created, in reverse order:
  1. bookings;
  2. desktops;
  3. every plan on the test's cards, including the plans the page created;
  4. the cards and their rules.
- Cleanup errors are ignored, so they don't hide the test's own failure.
- Seeded cards, plans and categories are never changed.
- The stubs of scenarios 9–11 live in the browser only, and nothing they answer reaches the server.

## APIs touched

| Call                                                        | Used for                                           |
| ----------------------------------------------------------- | -------------------------------------------------- |
| `GET /api/v4/items/reservables/gpus`                        | The rows. 403 for a manager without `plannings`    |
| `GET /api/v4/items/planning/{card}?start=&end=`             | One card's plans over the loaded dates             |
| `GET /api/v4/item/reservables-planner/{plan}/bookings`      | The bookings count (administrators)                |
| `POST /api/v4/item/planning`                                | Create. 409 on an overlap                          |
| `PUT /api/v4/item/reservables-planner/{plan}/{start}/{end}` | Change. Cancels the bookings outside the new dates |
| `DELETE /api/v4/item/planning/{plan}`                       | Delete, with its bookings                          |

The setup also uses the calls of `fixtures/bookings.ts`: cards, profiles, rules, desktops and bookings.

## Not covered

- **A manager with the plannings permission, and cards delegated to a category.** Both need a category
  that the shared seed doesn't have.
- **Live updates.** The page refetches plans when the window gets focus, and plan socket events don't
  refresh it.
- **Moving the view by scrolling.** The date dropdowns cover moving the loaded window.
- **The API joining contiguous plans.** Covered by `testing/e2e/specs/vue2/planning.md`, scenario P3.
- **Dragging at Week and Month**, beyond switching to those scales.
- **Labels in other languages.** The Storybook stories cover Catalan.
