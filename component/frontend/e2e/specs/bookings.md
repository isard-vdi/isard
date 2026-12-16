# Desktop and deployment bookings view

Scenarios of `/frontend/bookings/{desktop|deployment}/{id}`. The browser clock is pinned to Wednesday
06:00 UTC of next week (UTC, en-US), so every date is in the server future and does not depend on the
day the suite runs. Each test seeds its own GPU profile, rules, plans, desktops and bookings through the
API and removes them afterwards. Cards read as "Title HH:MM AM – HH:MM AM"; a plan window ends one minute
before the plan does.

Cards of the availability layer: "Available", "Overridable" (a booking of lower priority that the viewer
outranks), "Fully booked" (a plan window with no free unit for the viewer) and "No plan" (dates no plan covers).

1. Desktop with a continuous plan and bookings shows them, the availability and the status bar.
2. Fragmented plan with the strict rule (limits 0, 30 and 1) shows every window and the limits,
   leaving out the advance time of 0.
3. GPU without any plan shows the dates as unavailable.
4. Desktop without a GPU profile shows the no-GPU-profile state.
5. Profile that the role is not allowed to use shows the no-GPU-profile state.
6. Two GPUs with the capacity of one used up show a fully booked window.
7. Deployment with bookings shows them, and a user is denied access.
8. A desktop that does not exist shows the load error and its retry button, as an admin.
9. The availability and bookings layers toggle, and the month view lists the bookings and marks
   the days that can be booked.
   9a. A user who cannot see the desktop is sent to the access denied page.
10. A booking of lower priority shows as overridable to the user who outranks it.
11. A booking of higher priority leaves the window unavailable, not overridable.
12. A booking of the same priority is not overridable either.
13. A plan window held only by overridable bookings still counts as bookable.
14. The availability layer hides and shows the overridable windows.
15. The status bar shows the limits of the rule that makes the viewer outrank.
