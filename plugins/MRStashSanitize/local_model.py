"""Organize: the way to a local model server. The only module that talks to anything but Stash.

The server is any program with an OpenAI-style API on this machine or the local network (Ollama, LM Studio, llama.cpp's server and
the like): GET /v1/models and POST /v1/chat/completions. Rules kept here and nowhere else:

* Requests go to the one address the user entered, to nothing else: `Net` connects only to an address on this machine or the
  local network (looked up once, and that address is the one used), ignores proxy settings and follows no redirect. There is no
  fallback to another server or model, and models whose name ends in "cloud" are refused.
* A server may declare in its /v1/models answer that it never passes requests on to another network: `"local_only": true`. It is
  asked again right before every request, and if it stops saying so, nothing more is sent. For a server that doesn't say, the
  user has to confirm its address first.
* The API key is in a 0600 file in the plugin's private folder, together with the address it was entered for, and goes to no other
  address. It is never in Stash's settings, an answer or a log.
* Error texts are written here. Nothing a server answered is passed on, because it could quote what was sent.
"""
import email.utils
import http.client
import ipaddress
import json
import os
import queue
import re
import socket
import ssl
import threading
import time
import urllib.parse

KEY_FILE, SETTINGS_FILE = "local_model.key", "model.json"
LOCAL_NETS = [ipaddress.ip_network(n) for n in ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16",
                                                "100.64.0.0/10", "::1/128", "fc00::/7", "fe80::/10")]
PREFERRED = ("qwen4:35b-a3b", "gemma4:12b", "qwen3-vl:8b-instruct")    # tried in this order while no model is chosen
NOT_NOW = (429, 502, 503, 504)          # busy or starting up: ask again
REJECTED = (400, 415, 422, 500, 501)    # perhaps a field the server doesn't know: ask in a simpler form
FORMS = ((True, True), (False, True), (True, False), (False, False))        # with reasoning_effort? with response_format?
MAX_ANSWER = 1 << 20


class LocalError(Exception):
    """It can't work like this; the text is for the user."""


class Busy(Exception):
    """Not now: the server is busy or starting up. Ask again later, after `retry` seconds if it said so. `hint`: what to check, for the settings form."""

    def __init__(self, text, retry=None, hint=""):
        super().__init__(text)
        self.retry, self.hint = retry, hint


class BadAnswer(Exception):
    """This request failed: `kind` is timeout, broken, refused, length, json or http (then with `status`)."""

    def __init__(self, kind, status=0):
        super().__init__(kind)
        self.kind, self.status = kind, status


class Stopped(Exception):
    """The user pressed Stop."""


# ── Private files ─────────────────────────────────────────────────────────────

def write_private(path, data):
    tmp = f"{path}.{os.getpid()}.tmp"
    if os.path.exists(tmp):
        os.unlink(tmp)
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def read_private(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


# ── The network ───────────────────────────────────────────────────────────────

def address_of(text):
    """The server's base address, without /v1: scheme://host:port[/path], or LocalError."""
    text = str(text or "").strip()
    if text and "://" not in text:
        text = "http://" + text
    try:
        p = urllib.parse.urlsplit(text)
        port = p.port or {"http": 80, "https": 443}.get(p.scheme)
    except ValueError:
        p = port = None
    path = p.path.rstrip("/").removesuffix("/v1").rstrip("/") if p else ""
    if not p or p.scheme not in ("http", "https") or not p.hostname or "@" in p.netloc or p.query or p.fragment \
            or not re.fullmatch(r"[A-Za-z0-9._:%-]+", p.hostname) or not re.fullmatch(r"(/[A-Za-z0-9_~-][A-Za-z0-9._~-]*)*", path):
        raise LocalError("That isn't an address the plugin can use. It looks like http://192.168.1.20:11434 or https://models.example/v1.")
    host = f"[{p.hostname}]" if ":" in p.hostname else p.hostname
    return f"{p.scheme}://{host}:{port}{path}"


def context(ca=""):
    """The system's certificates, and the user's own CA if there is one."""
    ctx = ssl.create_default_context()
    if ca:
        try:
            if "PRIVATE KEY" in ca:
                raise ValueError
            ctx.load_verify_locations(cadata=ca)
        except (ssl.SSLError, ValueError):
            raise LocalError("That isn't a CA certificate in PEM form (-----BEGIN CERTIFICATE-----).")
    return ctx


class Net:
    """Every request goes through open(), to one base address on this machine or the local network."""

    def __init__(self, resolve=None, connect=None):
        self.resolve, self.connect = resolve or socket.getaddrinfo, connect or socket.create_connection

    def address(self, host, port):
        """The one address to connect to. All the name's addresses have to be local."""
        try:
            found = [ipaddress.ip_address(a[4][0].split("%")[0]) for a in self.resolve(host, port, type=socket.SOCK_STREAM)]
        except (OSError, ValueError, UnicodeError):
            raise LocalError(f"The name {host} can't be looked up from where Stash runs. A name that only your router knows is often unknown inside a container, "
                             "above all behind a VPN container such as gluetun. Enter the server's IP address instead, or give the container the name with extra_hosts (see the README).")
        found = [getattr(a, "ipv4_mapped", None) or a for a in found]
        if not found or not all(any(a.version == n.version and a in n for n in LOCAL_NETS) for a in found):
            raise LocalError(f"{host} isn't on your local network, so nothing is sent there.")
        return str(found[0])

    def open(self, method, base, path, body=None, headers=None, timeout=10, hold=None, ca=""):
        """(connection, response); hold(socket) is called before anything is sent, so that the caller can break it off. Raises LocalError when it isn't allowed and OSError when it can't be reached."""
        p = urllib.parse.urlsplit(base)
        ip = self.address(p.hostname, p.port)
        conn = http.client.HTTPConnection(p.hostname, p.port, timeout=timeout)
        sock = self.connect((ip, p.port), min(timeout, 10))
        try:
            if p.scheme == "https":
                sock = context(ca).wrap_socket(sock, server_hostname=p.hostname)
            sock.settimeout(timeout)
            conn.sock = sock
            if hold:
                hold(sock)
            data = None if body is None else json.dumps(body).encode()
            conn.request(method, p.path + path, data, {"Accept": "application/json", "Connection": "close",
                                                       **({"Content-Type": "application/json"} if data else {}), **(headers or {})})
            return conn, conn.getresponse()
        except http.client.HTTPException as e:
            sock.close()
            raise OSError(type(e).__name__)
        except BaseException:
            sock.close()
            raise


def retry_after(r):
    """The seconds of a Retry-After header, or None."""
    v = (r.getheader("Retry-After") or "").strip()
    if v.isascii() and v.isdigit():
        return int(v[:6])
    try:
        return max(0, int(email.utils.parsedate_to_datetime(v).timestamp() - time.time()))
    except (TypeError, ValueError, OverflowError):
        return None


def refuse(r):
    """Raise for a status that means the same for every request; the others are the caller's."""
    if r.status in NOT_NOW:
        raise Busy("The local model server is busy or starting up", retry_after(r))
    if r.status in (401, 403):
        raise LocalError("The local model server doesn't accept the API key, or wants one. Enter it under Local model.")
    if 300 <= r.status < 400:
        raise LocalError("The local model server sends requests on to another address. That isn't followed; enter the right address under Local model (if it starts with http://, try https://).")


def tls_problem(e, address, ca):
    """What to do about a failed https connection, or "" if it may just be down."""
    if isinstance(e, ssl.SSLCertVerificationError):
        start, host = "The local model server's certificate isn't accepted: ", urllib.parse.urlsplit(address).hostname
        if e.verify_code in (9, 10):                # X509_V_ERR_CERT_NOT_YET_VALID, _HAS_EXPIRED
            return start + "it has expired or isn't valid yet. Renew it on the server, and check the clock where Stash runs."
        if e.verify_code in (62, 64):               # X509_V_ERR_HOSTNAME_MISMATCH, _IP_ADDRESS_MISMATCH
            return start + f"it isn't made for {host}. Enter the address the certificate is made for under Local model."
        if ca:
            return start + "it doesn't belong to the CA certificate you entered. Paste the right one under Local model."
        return (start + "Stash doesn't know the CA that signed it. Paste that CA's certificate under Local model: the whole text of its file, from "
                f"-----BEGIN CERTIFICATE----- to -----END CERTIFICATE-----, never a key. GenHub offers it at {urllib.parse.urljoin(address, '/ca.crt')}; other servers keep it in their own settings.")
    reason = getattr(e, "reason", None) or ""
    if reason in ("WRONG_VERSION_NUMBER", "RECORD_LAYER_FAILURE", "HTTP_REQUEST"):
        return "There is no https at that address and port. Try http:// under Local model, or another port."
    if "ALERT_INTERNAL_ERROR" in reason or "UNRECOGNIZED_NAME" in reason:
        return "The server at that address has no certificate for it. Enter the server's name instead of its IP address, or another port, under Local model."
    return ""


def is_cloud(model):
    return model.lower().endswith(("-cloud", ":cloud"))


# ── The server ────────────────────────────────────────────────────────────────

class LocalModel:
    """The server's settings, whether names may go there, and one chat request at a time."""

    def __init__(self, folder, net=None, now=time.monotonic):
        self.folder, self.now = folder, now
        self.net = net or Net()
        self.form, self.proven = 0, False           # the FORMS entry this server takes
        self.load()

    def path(self, name):
        return os.path.join(self.folder, name)

    def load(self):
        """`trust`: "declared" (the server says it is local only), "confirmed" (the user does) or "", for `address` alone."""
        self.settings = {"enabled": False, "model": "", "address": "", "ca": "", "trust": "", **(read_private(self.path(SETTINGS_FILE)) or {})}

    def _trust(self, value):
        """Note who vouches for the address, without undoing what was saved in the tab meanwhile."""
        address = self.settings["address"]
        self.settings["trust"] = value
        saved = {**self.settings, **(read_private(self.path(SETTINGS_FILE)) or {})}
        if saved["address"] == address:
            write_private(self.path(SETTINGS_FILE), {**saved, "trust": value})

    def key(self):
        """The API key, only if it was entered for the present address."""
        d = read_private(self.path(KEY_FILE)) or {}
        return d.get("key") or "" if self.settings["address"] and d.get("address") == self.settings["address"] else ""

    def _forget_key(self):
        if os.path.exists(self.path(KEY_FILE)):
            os.unlink(self.path(KEY_FILE))

    def save(self, enabled=None, model=None, address=None, key=None, ca=None, confirm=None, forget=False):
        """`confirm`: the address the user vouches for. An empty `key` leaves the key as it is; a new address drops it."""
        s, key = dict(self.settings), str(key or "").strip()
        if address is not None:                     # all checked before anything is written
            address = address_of(address)
            p = urllib.parse.urlsplit(address)
            self.net.address(p.hostname, p.port)
            if address != s["address"]:
                s.update(address=address, ca="", trust="", model="")
        if forget:
            s.update(address="", ca="", trust="", model="")
        if ca is not None:
            s["ca"] = str(ca).strip()[:100000]
            context(s["ca"])
        if key and (not s["address"] or not re.fullmatch(r"[\x21-\x7e]{1,4096}", key)):
            raise LocalError("That API key can't be used: it has spaces or other characters that don't belong in one." if s["address"]
                             else "Enter the server's address too.")
        if confirm is not None:
            if not s["address"] or confirm != s["address"]:
                raise LocalError("The address was changed meanwhile. Look at it again.")
            s["trust"] = "confirmed"
        if enabled is not None:
            s["enabled"] = enabled is True
        if model is not None:
            s["model"] = str(model).strip()[:200]
            if is_cloud(s["model"]):
                raise LocalError("Cloud models aren't used.")
        if s["address"] != self.settings["address"]:
            self._forget_key()
            self.form, self.proven = 0, False
        self.settings = s
        write_private(self.path(SETTINGS_FILE), s)
        if key:
            write_private(self.path(KEY_FILE), {"address": s["address"], "key": key})

    def _open(self, method, path, body=None, headers=None, timeout=10, hold=None):
        if not self.settings["address"]:
            raise LocalError("No local model server is set. Enter its address under Local model.")
        key = self.key()
        return self.net.open(method, self.settings["address"], path, body, {**({"Authorization": "Bearer " + key} if key else {}), **(headers or {})},
                             timeout, hold, self.settings["ca"])

    def look(self):
        """{"models", "local_only"} as the server says now. Sends no names."""
        try:
            conn, r = self._open("GET", "/v1/models")
            try:
                refuse(r)
                raw = r.read(8 * MAX_ANSWER)
            finally:
                r.close()
                conn.close()
        except (OSError, http.client.HTTPException) as e:
            problem = tls_problem(e, self.settings["address"], self.settings["ca"]) if isinstance(e, ssl.SSLError) else ""
            if problem:
                raise LocalError(problem)
            raise Busy("The local model server doesn't answer", hint=". Check that it runs and that address and port are right. If Stash runs in a container behind a VPN "
                       "container such as gluetun, that one has to let it reach your network (FIREWALL_OUTBOUND_SUBNETS, see the README).")
        try:
            d = json.loads(raw)
        except ValueError:
            d = None
        if r.status != 200 or not isinstance(d, dict) or not isinstance(d.get("data") or [], list):
            raise LocalError("There is no OpenAI-style model server at that address (GET /v1/models doesn't answer as one).")
        ids = [m.get("id") for m in d.get("data") or [] if isinstance(m, dict)]
        return {"models": [m for m in dict.fromkeys(i for i in ids if isinstance(i, str)) if m and not is_cloud(m)], "local_only": d.get("local_only") is True}

    def may_send(self, seen):
        """LocalError unless names may go to the server that answered `seen`."""
        trust = self.settings["trust"]
        if seen["local_only"]:
            if trust != "declared":
                self._trust("declared")
        elif trust == "declared":
            raise LocalError("The local model server no longer says that it keeps requests local, so nothing is sent to it. Look at Local model.")
        elif trust != "confirmed":
            raise LocalError("The local model server doesn't say whether it keeps requests local. Confirm it under Local model first.")

    def choose(self, models):
        want = self.settings["model"]
        if want:
            if is_cloud(want) or want not in models:
                raise LocalError(f"The local model server doesn't have the model {want}. Pick another under Local model.")
            return want
        pick = self.automatic(models)
        if not pick:
            raise LocalError("Pick a model under Local model." if models else "The local model server has no model.")
        return pick

    @staticmethod
    def automatic(models):
        return next((m for m in PREFERRED if m in models), models[0] if len(models) == 1 else "")

    def ready(self):
        """The model to ask. Right before every request: is the server there, may it get names, does it have the model?"""
        was = self.settings
        self.load()                                 # the tab may have changed it meanwhile
        if self.settings["address"] != was["address"] or was["enabled"] and not self.settings["enabled"]:
            raise LocalError("The local model server was changed or switched off meanwhile.")
        seen = self.look()
        self.may_send(seen)
        return self.choose(seen["models"])

    def chat(self, model, system, user, schema, max_tokens, stop=lambda: False, **limits):
        """The answer's text. Call ready() first. A server that refuses an optional field is asked again without it."""
        while True:
            effort, form = FORMS[self.form]
            body = {"model": model, "stream": True, "temperature": 0, "seed": 1, "max_tokens": max_tokens,
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
            if effort:
                body["reasoning_effort"] = "none"
            if form:
                body["response_format"] = {"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": schema}}
            else:
                body["messages"][0]["content"] += "\nThe JSON has to match this JSON schema:\n" + json.dumps(schema)
            try:
                text = self._chat(body, stop, **limits)
                self.proven = True
                return text
            except BadAnswer as e:
                if e.kind != "http" or e.status not in REJECTED or self.proven:
                    raise
                self.form = (self.form + 1) % len(FORMS)
                if not self.form:
                    raise
            if stop():
                raise Stopped()
            if self.ready() != model:
                raise LocalError("The model was changed meanwhile. Start again.")

    def _chat(self, body, stop, first=330, idle=60, total=240):
        """Streams, so that Stop works at once and a stalled answer is noticed."""
        q, box = queue.Queue(), {}

        def run():
            conn = r = None
            try:
                conn, r = self._open("POST", "/v1/chat/completions", body, {"Accept": "text/event-stream"}, first + 5, lambda s: box.update(sock=s))
                refuse(r)
                if r.status != 200:
                    raise BadAnswer("http", r.status)
                while True:
                    line = r.readline(MAX_ANSWER)
                    if not line:
                        break
                    q.put(("line", line))
                q.put(("end", None))
            except (LocalError, Busy, BadAnswer) as e:
                q.put(("raise", e))
            except Exception:                       # noqa: BLE001  reset, timeout, closed by us
                q.put(("lost", None))
            finally:
                for x in (r, conn):
                    if x:
                        x.close()

        threading.Thread(target=run, daemon=True).start()
        parts, size, begun, t0, last = [], 0, None, self.now(), self.now()
        try:
            while True:
                if stop():
                    raise Stopped()
                t = self.now()
                if (begun is None and t - t0 > first) or (begun is not None and (t - last > idle or t - begun > total)):
                    raise BadAnswer("timeout")
                try:
                    what, a = q.get(timeout=0.25)
                except queue.Empty:
                    continue
                if what == "raise":
                    raise a
                if what == "lost":
                    if begun is None:
                        raise Busy("The local model server broke off the connection")
                    raise BadAnswer("broken")
                if what == "end":
                    raise BadAnswer("broken")       # a complete answer ends with [DONE]
                line = a.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                if line[5:].strip() == "[DONE]":
                    return "".join(parts)
                try:
                    chunk = json.loads(line[5:])
                    if chunk.get("error"):          # before the first word it may be about a field, as a status 400 is
                        raise BadAnswer("broken") if begun else BadAnswer("http", 400)
                    choice = (chunk.get("choices") or [{}])[0]
                    got = (choice.get("delta") or {}).get("content") or ""
                except (ValueError, AttributeError, TypeError, IndexError, KeyError):
                    continue
                last, begun = self.now(), begun or self.now()
                size += len(got)
                if choice.get("finish_reason") == "length" or size > MAX_ANSWER:
                    raise BadAnswer("length")
                parts.append(got)
        finally:
            if box.get("sock"):                     # an unfinished request ends here; the server notices
                try:
                    box["sock"].shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def overview(self):
        """What the settings form shows. Never the key, only whether there is one. `local_only`: what the server says now, None if it didn't answer."""
        s = self.settings
        out = {"enabled": s["enabled"], "model": s["model"], "address": s["address"], "key": bool(self.key()), "ca": bool(s["ca"]),
               "models": [], "auto": "", "local_only": None, "trust": s["trust"], "confirm": False, "problem": ""}
        if s["address"]:
            try:
                seen = self.look()
                out.update(seen, auto=self.automatic(seen["models"]), confirm=not seen["local_only"] and s["trust"] != "confirmed")
                self.may_send(seen)
                out["trust"] = self.settings["trust"]
                self.choose(seen["models"])
            except (LocalError, Busy) as e:
                out["problem"] = str(e) + getattr(e, "hint", "")
        return out


# ── Reading an answer ─────────────────────────────────────────────────────────

REFUSAL = re.compile(r"^\W*(i'?m sorry|sorry|i (?:can ?not|can'?t|won'?t|am unable|'?m unable|am not able)|i must decline|as an ai|unfortunately)", re.I)


def parse(text):
    """The JSON object in an answer. BadAnswer("refused") for a refusal in words, BadAnswer("json") for anything else."""
    text = re.sub(r"<think>.*?(</think>|$)", "", text or "", flags=re.S | re.I).replace("\u2019", "'").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        d = json.loads(text)
    except ValueError:
        raise BadAnswer("refused" if REFUSAL.match(text) else "json")
    if not isinstance(d, dict):
        raise BadAnswer("json")
    return d
