# Approving from your phone (MR Stash for iPhone)

A paired device can approve pairing requests too, once you allow it: in
Stash, **Device Auth → Devices**, tick **Can approve pairings** on that
device's card (off by default; only the Stash UI can turn it on). The MR Stash
iPhone app then notifies you when a headset asks to pair. Tapping the
notification only opens the app on the request (device name, code, when and
from which address it asked); you approve or deny it there. Devices approved
this way show **Approved by <device>** in the list.

The app reads `GET /approvals` (a long-poll: pass the `seq` from the last
answer as `since` and `wait=25`, and the sidecar answers as soon as a request
appears or is resolved) and sends `POST /approvals/approve` or
`/approvals/deny` with `{"code": "483921"}`, all with its device token.
Without the switch `/approvals` answers `{"allowed": false}` and the other two
answer 403.

You can also approve a code in Stash itself from the phone's browser (the
pairing screen's **Open Stash in browser** link). On a phone held upright Stash
puts its navbar at the bottom of the screen: with MRStashHub, tap the MRStash
logo there and the menu opens upwards (MRStashHub 1.0.1 or later; 1.0.0 opened
it below the screen, so no entries showed). The Device Auth window fits phone
screens from 0.11.1: the code and its Approve / Deny buttons wrap onto their own
line.

---

Back to the [README](../README.md).
