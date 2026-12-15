# Delete a booking from the item bookings view

Scenarios of the booking modal on `/frontend/bookings/{desktop|deployment}/{id}`. The browser clock is pinned
to Wednesday 06:00 UTC of next week (UTC, en-US). Each test seeds its own GPU profile, plan, item and booking
through the API and removes them afterwards.

1. Clicking a booking that has started opens its title and times, read only.
2. Delete removes the booking from the calendar.
3. Cancel closes the modal and keeps the booking.
4. Deleting one booking leaves the others of the desktop.
5. A deployment owner deletes a deployment booking.
6. A deployment owner deletes a booking of a co-owner.
7. A booking that has already started can be deleted.

Not covered: a server refusal of the delete.
