"""Watch and control the pump from another computer, over Tailscale.

The computer cabled to the pump runs the app as usual and, when Settings > Sharing says so, also
answers other copies of the app over HTTP on its Tailscale address. It stays the only one talking
to the pump: another computer sees what its screen shows and asks it to do things (Start, Stop,
a swap's Done...), which it then does exactly as if someone had pressed the button there.

    POST /pair      {"code", "name"} -> {"token", "computer"}: a 6-digit code from the pump's
                    computer gets a token of this computer's own
    GET  /state     what the pump's computer shows: the pump, the column run, its log
                    (``?since=<n>``: only log lines after line n)
    POST /command   {"command", "args"} -> {"ok", "messages"}: one action, done on the pump's
                    computer (refused with 403 when that computer allows watching only)

Every request but /pair needs ``Authorization: Bearer <token>``. The pump's computer keeps only
each token's SHA-256 hash, in ``paired_computers.json`` in its app folder (gitignored, never
synced); the other computer keeps its token in ``remote_credentials.json`` in its own app folder.
The server listens on the computer's Tailscale address only and refuses any connection that isn't
from a Tailscale address or this computer. Bodies are JSON, at most 64 KB. See SECURITY.md.

No Qt here: ``remote_ui.py`` connects this to the window. Tests drive both ends on 127.0.0.1.
"""

import hashlib
import hmac
import http.client
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import threading
import time
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger("masterflex_pump.remote")

DEFAULT_PORT = 8651
MAX_BODY = 64 * 1024  # bytes in a request
MAX_REPLY = 4 * 1024 * 1024  # bytes the client reads from an answer
REQUEST_TIMEOUT = 10.0  # seconds a connection may stay silent
CLIENT_TIMEOUT = 8.0  # seconds the client waits for an answer
PAIR_MINUTES = 10  # how long a pairing code works
PAIR_TRIES = 5  # wrong codes before it stops working
PAIR_DELAY = 0.5  # seconds a wrong code waits before the answer (slows guessing)
MAX_NAME = 60  # characters in a computer's name
TAILSCALE_NETS = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))
TAILSCALE_DNS = "100.100.100.100"  # Tailscale's own resolver: a route to it goes out the tailnet
PAIRED_FILE = "paired_computers.json"
CREDENTIALS_FILE = "remote_credentials.json"
ACCESS_MODES = ("off", "watch", "control")
_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,128}")
_HOST = re.compile(r"[A-Za-z0-9._-]{1,253}")
_KEY = re.compile(r"[^0-9a-f]")


class RemoteError(Exception):
    """Remote access didn't work; the message says why in plain words. ``status`` is the HTTP
    status code when the other computer answered (401 = not paired, 403 = watching only)."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


# --- tokens, codes, addresses ---------------------------------------------------------------------


def new_token():
    """A 256-bit random token (43 URL-safe characters), never starting with "-"."""
    while True:
        token = secrets.token_urlsafe(32)
        if not token.startswith("-"):
            return token


def token_hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_code():
    return f"{secrets.randbelow(10**6):06d}"


def clean_name(name):
    """A computer's name as shown in the lists and logs: printable, one line, short."""
    text = re.sub(r"[^\w .'()&+-]", "", " ".join(str(name or "").split()), flags=re.UNICODE)
    return " ".join(text.split())[:MAX_NAME] or "another computer"


def is_tailscale(ip):
    try:
        addr = ipaddress.ip_address(str(ip).split("%")[0])
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return any(addr in net for net in TAILSCALE_NETS)


def peer_allowed(ip):
    """Only Tailscale addresses and this computer itself may connect."""
    try:
        addr = ipaddress.ip_address(str(ip).split("%")[0])
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_loopback or is_tailscale(addr)


def tailscale_address():
    """This computer's Tailscale IPv4 address, or "" when Tailscale isn't running. Found by asking
    which local address a route to Tailscale's resolver uses (a UDP "connect" sends nothing)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((TAILSCALE_DNS, 53))
            ip = s.getsockname()[0]
    except OSError:
        return ""
    return ip if is_tailscale(ip) else ""


def split_address(text, default_port=DEFAULT_PORT):
    """``"lab-pc"``, ``"name:8651"``, ``"100.64.1.2"`` or ``http://name:8651`` ->
    (host, port). Raises RemoteError for anything else."""
    text = (text or "").strip()
    if not text:
        raise RemoteError("Type the other computer's Tailscale name, e.g. lab-pc.")
    if "://" not in text:
        text = "http://" + text
    try:
        parts = urllib.parse.urlsplit(text)
        port = parts.port or default_port
    except ValueError as e:
        raise RemoteError(f"That isn't a computer name or address ({e}).") from None
    host = parts.hostname or ""
    if parts.scheme != "http" or not host or (parts.path not in ("", "/")) or parts.query:
        raise RemoteError("Type just the computer's Tailscale name (and :port if it isn't 8651).")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if not _HOST.fullmatch(host):
            raise RemoteError("That isn't a computer name or address.") from None
    return host, port


def address_key(host, port):
    return f"{host.lower()}:{port}"


def is_ip(host):
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


# --- files ----------------------------------------------------------------------------------------


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_private(path, data):
    """Write JSON readable by this user only (on Windows the user's own folder is already private)."""
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


class PairedComputers:
    """The pump's computer's list of paired computers: a name and its token's hash each."""

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()

    def _load(self):
        items = _read_json(self.path).get("computers")
        return [c for c in items if isinstance(c, dict) and "hash" in c] if isinstance(items, list) else []

    def list(self):
        with self._lock:
            return [{"name": c.get("name", ""), "added": c.get("added", "")} for c in self._load()]

    def add(self, name):
        """A new token for ``name`` (replacing an older one of the same name). Returns the token."""
        name = clean_name(name)
        token = new_token()
        with self._lock:
            items = [c for c in self._load() if c.get("name") != name]
            items.append({"name": name, "hash": token_hash(token), "added": time.strftime("%Y-%m-%d %H:%M")})
            _write_private(self.path, {"computers": items})
        return token

    def check(self, token):
        """The paired computer's name for ``token``, or None. Compares every hash in constant time."""
        if not token or not _TOKEN.fullmatch(token):
            return None
        wanted = token_hash(token)
        found = None
        with self._lock:
            for c in self._load():
                if hmac.compare_digest(str(c.get("hash", "")), wanted):
                    found = c.get("name") or "another computer"
        return found

    def remove(self, name):
        with self._lock:
            items = self._load()
            kept = [c for c in items if c.get("name") != name]
            if len(kept) != len(items):
                _write_private(self.path, {"computers": kept})
                return True
        return False


class Pairing:
    """The pairing window on the pump's computer: one 6-digit code, a few minutes, a few tries."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._lock = threading.Lock()
        self.code = ""
        self._until = 0.0
        self._tries = 0

    def open(self):
        with self._lock:
            self.code = new_code()
            self._until = self.clock() + PAIR_MINUTES * 60
            self._tries = PAIR_TRIES
            return self.code

    def close(self):
        with self._lock:
            self.code, self._until, self._tries = "", 0.0, 0

    def seconds_left(self):
        with self._lock:
            if not self.code or self._tries <= 0:
                return 0
            return max(0, int(self._until - self.clock()))

    def take(self, code):
        """True (and the window closes) if ``code`` is right; a wrong one uses up a try."""
        with self._lock:
            if not self.code or self._tries <= 0 or self.clock() > self._until:
                return False
            if hmac.compare_digest(str(code).strip(), self.code):
                self.code, self._until, self._tries = "", 0.0, 0
                return True
            self._tries -= 1
            return False


class Credentials:
    """The other computer's side: the token for each pump computer it paired with."""

    def __init__(self, path):
        self.path = path

    def servers(self):
        """{"host:port": {"token", "computer"}} for every pump computer paired with."""
        servers = _read_json(self.path).get("servers")
        if not isinstance(servers, dict):
            return {}
        return {k: v for k, v in servers.items() if isinstance(k, str) and isinstance(v, dict)}

    def get(self, host, port):
        item = (_read_json(self.path).get("servers") or {}).get(address_key(host, port))
        return item.get("token", "") if isinstance(item, dict) else ""

    def set(self, host, port, token, computer=""):
        data = _read_json(self.path)
        servers = data.get("servers") if isinstance(data.get("servers"), dict) else {}
        servers[address_key(host, port)] = {"token": token, "computer": clean_name(computer)}
        _write_private(self.path, {"servers": servers})

    def forget(self, host, port):
        data = _read_json(self.path)
        servers = data.get("servers") if isinstance(data.get("servers"), dict) else {}
        if servers.pop(address_key(host, port), None) is not None:
            _write_private(self.path, {"servers": servers})


# --- the server (on the pump's computer) -----------------------------------------------------------


class _HTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, address, handler, app):
        self.address_family = socket.AF_INET6 if ":" in address[0] else socket.AF_INET
        self.app = app
        super().__init__(address, handler)


class _Handler(BaseHTTPRequestHandler):
    server_version = "MasterflexPump"
    sys_version = ""
    timeout = REQUEST_TIMEOUT
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # requests go to our own log, never the token
        log.debug("remote %s %s", self.client_address[0], fmt % args)

    def _reply(self, status, data):
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def _refuse(self, status, message):
        self._reply(status, {"error": message})

    def _body(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            self._refuse(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Request too large.")
            return None
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, UnicodeDecodeError):
            self._refuse(HTTPStatus.BAD_REQUEST, "Not JSON.")
            return None
        if not isinstance(data, dict):
            self._refuse(HTTPStatus.BAD_REQUEST, "Not a JSON object.")
            return None
        return data

    def _who(self):
        """The paired computer's name, or None after answering 401."""
        auth = self.headers.get("Authorization", "")
        token = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
        name = self.server.app.paired.check(token)
        if name is None:
            self._refuse(HTTPStatus.UNAUTHORIZED, "This computer isn't paired with the pump's computer.")
        return name

    def _allowed(self):
        if peer_allowed(self.client_address[0]):
            return True
        log.warning("Remote: refused a connection from %s (not a Tailscale address)", self.client_address[0])
        self._refuse(HTTPStatus.FORBIDDEN, "Only computers on the tailnet can connect.")
        return False

    def do_GET(self):  # noqa: N802 - http.server's name
        if not self._allowed():
            return
        parts = urllib.parse.urlsplit(self.path)
        if parts.path != "/state":
            self._refuse(HTTPStatus.NOT_FOUND, "Not found.")
            return
        who = self._who()
        if who is None:
            return
        query = urllib.parse.parse_qs(parts.query)
        try:
            since = int((query.get("since") or ["0"])[0])
        except ValueError:
            since = 0
        # What the other computer already has (remote_view.py): the run and the run history are
        # sent again only when they changed.
        known = {key: _KEY.sub("", (query.get(key) or [""])[0])[:32] for key in ("run", "hist")}
        app = self.server.app
        try:
            state = app.get_state(since, known)
        except Exception as e:  # the window didn't answer in time, or it's closing
            self._refuse(HTTPStatus.SERVICE_UNAVAILABLE, f"The pump's computer didn't answer ({e}).")
            return
        state["access"] = app.access()
        app.seen(who)
        self._reply(HTTPStatus.OK, state)

    def do_POST(self):  # noqa: N802 - http.server's name
        if not self._allowed():
            return
        path = urllib.parse.urlsplit(self.path).path
        if path == "/pair":
            self._pair()
        elif path == "/command":
            self._command()
        else:
            self._refuse(HTTPStatus.NOT_FOUND, "Not found.")

    def _pair(self):
        data = self._body()
        if data is None:
            return
        app = self.server.app
        if not app.pairing.take(str(data.get("code", ""))):
            time.sleep(PAIR_DELAY)
            self._refuse(
                HTTPStatus.FORBIDDEN,
                "Wrong or expired code. On the pump's computer: Settings > Sharing > Pair a computer.",
            )
            return
        name = clean_name(data.get("name"))
        token = app.paired.add(name)
        log.info("Remote: paired %s", name)
        app.event(f"Paired {name} for remote access.")
        self._reply(HTTPStatus.OK, {"token": token, "computer": app.computer})

    def _command(self):
        who = self._who()
        if who is None:
            return
        data = self._body()
        if data is None:
            return
        app = self.server.app
        if app.access() != "control":
            self._refuse(HTTPStatus.FORBIDDEN, "The pump's computer allows watching only.")
            return
        command, args = data.get("command"), data.get("args") or {}
        if not isinstance(command, str) or not isinstance(args, dict):
            self._refuse(HTTPStatus.BAD_REQUEST, "No command.")
            return
        try:
            result = app.run_command(who, command, args)
        except Exception as e:
            self._refuse(HTTPStatus.SERVICE_UNAVAILABLE, f"The pump's computer didn't answer ({e}).")
            return
        app.seen(who)
        self._reply(HTTPStatus.OK, result)


class Server:
    """The HTTP side on the pump's computer. ``get_state(since, known)`` and ``run_command(who,
    command, args)`` come from the window (they run on its thread); ``access()`` says "watch" or "control"."""

    def __init__(self, paired, pairing, get_state, run_command, access, computer="", event=None):
        self.paired = paired
        self.pairing = pairing
        self.get_state = get_state
        self.run_command = run_command
        self.access = access
        self.computer = clean_name(computer)
        self.event = event or (lambda text: None)
        self._httpd = None
        self._thread = None
        self._seen = {}
        self._seen_lock = threading.Lock()

    @property
    def address(self):
        return self._httpd.server_address[:2] if self._httpd else None

    def start(self, host, port=DEFAULT_PORT):
        """Listen on ``host``:``port``. Raises OSError (port in use, address gone)."""
        self.stop()
        self._httpd = _HTTPServer((host, port), _Handler, self)
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="remote-api", daemon=True)
        self._thread.start()
        log.info("Remote: listening on %s:%s", host, self.address[1])

    def stop(self):
        httpd, self._httpd = self._httpd, None
        if httpd:
            httpd.shutdown()
            httpd.server_close()

    def seen(self, who):
        with self._seen_lock:
            self._seen[who] = time.time()

    def watchers(self, within=10.0):
        """Paired computers that asked for something in the last ``within`` seconds."""
        now = time.time()
        with self._seen_lock:
            return sorted(name for name, t in self._seen.items() if now - t <= within)


# --- the client (on the other computer) ------------------------------------------------------------


class Client:
    """Talks to the pump's computer. Never uses a proxy or follows a redirect, so the token goes
    only to the address typed."""

    def __init__(self, host, port=DEFAULT_PORT, token="", timeout=CLIENT_TIMEOUT):
        self.host, self.port, self.token, self.timeout = host, port, token, timeout

    def _ask(self, method, path, data=None, auth=True):
        body = None if data is None else json.dumps(data).encode("utf-8")
        headers = {"Accept": "application/json", "Connection": "close"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if auth:
            headers["Authorization"] = f"Bearer {self.token}"
        conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        try:
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read(MAX_REPLY + 1)
        except TimeoutError:
            raise RemoteError(f"{self.host} didn't answer in time.") from None
        except (OSError, http.client.HTTPException) as e:
            raise RemoteError(_plain_connect_error(self.host, e)) from None
        finally:
            conn.close()
        if len(raw) > MAX_REPLY:
            raise RemoteError(f"{self.host} sent too much.")
        try:
            reply = json.loads(raw or b"{}")
        except (ValueError, UnicodeDecodeError):
            raise RemoteError(f"{self.host} answered, but not as the pump app does.") from None
        if not isinstance(reply, dict):
            raise RemoteError(f"{self.host} answered, but not as the pump app does.")
        if resp.status != 200:
            raise RemoteError(str(reply.get("error") or f"{self.host} answered {resp.status}."), resp.status)
        return reply

    def pair(self, code, name):
        reply = self._ask("POST", "/pair", {"code": str(code).strip(), "name": clean_name(name)}, auth=False)
        token = str(reply.get("token", ""))
        if not _TOKEN.fullmatch(token):
            raise RemoteError("The pump's computer didn't send a usable token.")
        self.token = token
        return token, clean_name(reply.get("computer", ""))

    def state(self, since=0, run="", hist=""):
        query = urllib.parse.urlencode({"since": int(since), "run": run or "", "hist": hist or ""})
        return self._ask("GET", f"/state?{query}")

    def command(self, command, **args):
        return self._ask("POST", "/command", {"command": command, "args": args})


def _plain_connect_error(host, e):
    text = str(e)
    if isinstance(e, socket.gaierror) or "getaddrinfo" in text or "Name or service" in text:
        return f"Can't find {host}. Is Tailscale on here, and is the name right?"
    if isinstance(e, ConnectionRefusedError) or "refused" in text.lower():
        return (
            f"{host} refused the connection. Is the app open there, with Settings > Sharing set to "
            "allow other computers?"
        )
    return f"Can't reach {host} ({text or type(e).__name__})."
