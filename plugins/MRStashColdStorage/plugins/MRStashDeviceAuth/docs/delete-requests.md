# Delete requests and their undo window

Paired devices never delete anything themselves: a delete is a `delete_scene`
request in the sidecar's queue (`actions.json`), which an admin approves or
denies in **Device Auth → Actions**, or which runs at once when **Auto-approve
delete requests** is on.

Since 0.14.0 a request can carry `undo_seconds` (up to 60). The MR Stash iPhone
app's Play **delete mode** (a downvote asks to delete the scene, with an Undo
button for a few seconds) sends it. Until that window ends the request stays
**pending** whatever the settings: auto-approve waits for the end of the window
(also after a sidecar restart), and **Approve** in Stash skips it with "The
device can still undo this request", so the device's `POST /actions/cancel`
always works within the window. Deny works at any time. The device's view of the
request has `undo_until` (ISO time, empty when there is no window). An older
sidecar ignores `undo_seconds` and, with auto-approve on, deletes at once; the
app checks for 0.14.0 before it sends one.

---

Back to the [README](../README.md).
