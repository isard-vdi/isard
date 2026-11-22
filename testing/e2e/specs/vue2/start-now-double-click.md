# Start-now double submit — Vue 2 (old-frontend)

Contract for `tests/vue2/start-now-double-click.spec.js`
(`old-frontend/src/components/booking/StartNowModal.vue`).

## Behaviour

The start-now modal books the current window and then starts the desktop. A fast
double click on its **Start** button must send the now-booking **once**, not
twice: the handler guards against re-entry while a submit is in flight, and the
button is disabled for the duration.

- **SN-11** — open the modal for a bookable desktop, pick an end time, double
  click Start, and assert exactly one `POST /api/v4/item/booking/event`.

## Data

Creates a persistent desktop on the seeded always-plan vGPU
(`NVIDIA-T4-STARTNOW`) so pressing Start opens the start-now modal (not the
cannot-start modal). The desktop cannot boot without a GPU, so after the
assertion the test waits for it to settle and deletes the now-booking; the
desktop itself is tracked and torn down in teardown.
