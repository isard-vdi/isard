# Bookings summary

Scenarios of `/frontend/bookings/summary`: one calendar with every booking of the signed-in user. The browser
clock is pinned to Wednesday 06:00 UTC of next week (UTC, en-US). Each test seeds its own GPU profile, plan,
items and bookings through the API and removes them afterwards.

1. The bookings of two desktops show in one calendar, each card named after its desktop.
2. A desktop keeps its colour: its cards, its chip in the filter and its own bookings page use the same one.
3. The filter lists each desktop and deployment that has bookings, grouped.
4. Clicking a booking opens its details and a link to the item's bookings page.
5. Delete removes the booking from the summary.
6. A deployment booking names the deployment and links to its bookings page.
7. A month without bookings says so.
8. A booking opens and closes with the keyboard.
9. A cut title shows its full text and range in a tooltip.
10. A title that fits shows no tooltip.
11. The item filter searches, hides and shows desktops.
12. Hiding every item says so.
13. The page has no WCAG 2 A or AA violation.
14. Moving to another month keeps the calendar on screen and the focus on the Next button.
15. A deployment booking does not show to a user who is only a member of the deployment.
16. A deployment booking shows to a co-owner of the deployment.

Not covered: bookings of another user (the API never returns them) and a server refusal of the delete (covered
by the delete scenarios of the item view).
