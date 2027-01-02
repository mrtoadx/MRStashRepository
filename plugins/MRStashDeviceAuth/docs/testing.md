# Tests

```
pip install flask requests pyyaml     # or run them in python:3.12-slim
python3 -m unittest discover -s tests
```

`tests/test_undo_window.py` covers delete requests with an undo window (pending
and cancellable with auto-approve on, run after the window, skipped by an admin's
approve, bad values refused).

`tests/test_batch_requests.py` covers queueing many scenes at once (admin secret, duplicates, missing
scenes, and the confirmation and brakes when auto-approve is on).

`tests/test_self_approval.py` covers the flow in [self-approval.md](self-approval.md)
(pair, approve with the admin secret, fetch the token, revoke; nothing but the secret
approves; the raw API key is in none of the answers).

`tests/test_autostart.py` covers `--autostart` (address from `config.yml` and `STASH_*`, plugin turned
off, Stash not up yet) and runs real sidecar processes to check that simultaneous starts leave exactly
one. Those need Linux and a free port 9997, and are skipped otherwise.

`tests/test_sourcerer_tools.py` fakes Stash and covers the Sourcerer allowlist
(sync tasks run, the import and unknown arguments are refused, which report files
can be read), Sourcerer's folder rules, the Civitai key endpoint (saved/cleared and
merged with the other settings, never echoed, junk refused, needs a token and
plugin tools) and the masking of the key in `/graphql` answers (aliases, an empty
key, other answers passed through byte for byte).

`tests/test_organize_tools.py` fakes Stash and covers MRStashSanitize's Organize:
which tasks, operations, arguments and types pass, that booleans stay booleans,
plugin refusals and Stash errors, token and plugin tools, and that the model
server's key isn't logged.

`tests/test_cold_storage_tools.py` fakes Stash and covers MRStashColdStorage: which operations,
arguments and types pass, that its settings, login, key, files and tasks don't, and that the examples
in [cold-storage.md](cold-storage.md) are valid JSON.

---

Back to the [README](../README.md).
