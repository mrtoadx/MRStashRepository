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

## Many scenes at once

Since 0.16.0 a plugin in the Stash page can queue up to 200 scenes per call with
`POST /actions/request-batch` (admin secret). MRStashReaper uses it through
`window.MRStashDeviceAuth.requestDeletes()`. Each scene becomes an ordinary
request, shown as coming from "Stash Reaper", and a scene that already has a
pending request keeps that one.

With **Auto-approve delete requests** on, the call is refused with `409` and code
`auto_approve_on`, and nothing is queued, until it carries
`confirm_auto: {"delete_files": true|false}`: the page told the user that the
scenes are deleted right away, and whether their files are too. If the file
setting has changed since, it is refused again.

A confirmed batch runs in the background, one scene at a time. Scenes waiting
their turn can still be denied. Turning auto-approve off, or a sidecar restart,
leaves the rest pending for approval.

---

Back to the [README](../README.md).
