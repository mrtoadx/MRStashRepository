# Tests

```
pip install flask requests pyyaml     # or run them in python:3.12-slim
python3 -m unittest discover -s tests
```

`tests/test_undo_window.py` covers delete requests with an undo window (pending
and cancellable with auto-approve on, run after the window, skipped by an admin's
approve, bad values refused).

`tests/test_sourcerer_tools.py` fakes Stash and covers the Sourcerer allowlist
(sync tasks run, the import and unknown arguments are refused, which report files
can be read), Sourcerer's folder rules, the Civitai key endpoint (saved/cleared and
merged with the other settings, never echoed, junk refused, needs a token and
plugin tools) and the masking of the key in `/graphql` answers (aliases, an empty
key, other answers passed through byte for byte).

---

Back to the [README](../README.md).
