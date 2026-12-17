# Delete a desktop from the desktops list

Scenarios of the delete modal on `/frontend/desktops`: its recycle bin checkbox starts as the administration
default says. Each test creates its own desktop through the API and removes it afterwards.

The default and the cutoff time are stubbed in the browser: they are configuration of the whole installation, which
the other workers share. The DELETE request is stubbed too, so it never reaches the API.

1. With the recycle bin as default, the first delete after loading the list starts ticked and is sent as not permanent.
2. A default that arrives with the modal already open is applied, and the delete cannot be confirmed before it.
3. With the recycle bin off by default, the first delete starts unticked and permanent.
4. Unticking the checkbox and cancelling does not carry over to the next delete.

Not covered: the default failing to load, a temporary desktop, and a server refusal of the delete.
