# Create a booking from the item bookings view

Scenarios of the add booking form on `/frontend/bookings/{desktop|deployment}/{id}`. The browser clock is
pinned to Wednesday 06:00 UTC of next week (UTC, en-US), so the form opens at 06:15 and ends an hour later
(or at the rule's maximum time, if shorter). Each test seeds its own GPU profile, plan and desktop through
the API and removes them afterwards.

1. The add booking button opens the form with the next quarter hour and an hour.
2. A booking inside a plan window is created and drawn in the calendar.
3. The times of the form can be changed before the booking is created.
4. Cancel closes the form without creating a booking.
5. A deployment owner books a deployment.
6. A start in the past is refused by the form.
7. An end before the start is refused by the form.
8. A booking shorter than five minutes is refused by the form.
9. A booking outside every plan window is refused by the server.
10. A booking that overlaps one of the same desktop is refused by the server.
11. A booking longer than the rule allows is refused by the server.
12. A booking over the maximum number of bookings is refused by the server.
13. The form starts after the advance time of the user's rule, so the default booking is accepted.
14. A drag over a booking of the same desktop is refused with a message, and no form opens.
15. A drag that starts inside the advance time opens the form moved to the first valid start, and says why.

Not covered: the drag gesture itself (pointer capture and snapping are covered by the scheduler unit
tests); scenarios 14 and 15 only check what the form does with the range a drag produces.
