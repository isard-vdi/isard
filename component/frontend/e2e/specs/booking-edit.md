# Change a booking from the item bookings view

Scenarios of changing a booking on `/frontend/bookings/{desktop|deployment}/{id}`, from its modal or by
dragging its card. The browser clock is pinned to Wednesday 06:00 UTC of next week (UTC, en-US). Each test
seeds its own GPU profile, plan, desktop and bookings through the API and removes them afterwards. The
user's rule has no advance time, so a booking can change until five minutes before it starts.

A change asks first: the modal opens on "Change this booking?" with the new dates, and the card stays
where it was dropped. Back returns to the form with those dates, and closing the modal puts the card
back. "Change booking" sends `PUT /api/v4/item/booking/event/{id}/edit`.

1. Clicking an upcoming booking opens its fields editable, with Save and Delete.
2. Changing the dates in the modal asks first, then moves the booking.
3. Dragging a card down opens the change step. Back shows the moved dates, and Escape puts the card back
   without a request. Dragging again and confirming moves the booking.
4. Stretching the bottom edge makes the booking end later; stretching the top edge makes it start earlier.
5. Dragging a card sideways moves the booking to the next day.
6. A drag onto another booking of the desktop, or past the rule's maximum time, is refused with a message
   and sends nothing.
7. A move outside the plan window is refused by the server: the step shows why, and closing the modal puts
   the card back.
8. A booking that has started has no handles, and opens read only.
9. A drag into the advance time moves the booking to the first start allowed, and says why.
10. Stretching the bottom edge into the next day ends the booking there, at the time under the pointer.
11. A move partly over another user's booking of lower priority warns that it may be affected, and the server
    takes the change (an edit accepts what creating accepts).
12. A move onto another user's booking of the same priority is refused before sending: that time is fully booked.

Not covered: a deployment booking (the same view and request, covered by the unit tests), and a start
stretched into the advance time (the unit tests cover it).
