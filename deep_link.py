# -*- coding: utf-8 -*-
"""Custom URL protocol (teamsub://) registration, parsing, and single-instance loopback IPC."""
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse
import json
import os
import secrets
import socket
import sys
import threading


PROTOCOL_SCHEME = "teamsub"


def parse_deep_link(raw) -> str:
    """Extract a normalized session stem from a `teamsub://` URL or raw stem.

    Accepts:
      - teamsub://open?session=2026-12-28_100011_54fde0f621e2
      - teamsub://open?session=2026-12-28_100011_54fde0f621e2.sqlite3
      - teamsub://open/2026-12-28_100011_54fde0f621e2
      - 2026-12-28_100011_54fde0f621e2[.sqlite3|.md]

    Returns an empty string if the input is empty or unsafe (e.g. path traversal).
    """
    text = str(raw or "").strip().strip('"').strip("'")
    if not text:
        return ""

    candidate = text
    if "://" in text:
        parsed = urlparse(text)
        if parsed.scheme.lower() != PROTOCOL_SCHEME:
            return ""
        qs = parse_qs(parsed.query)
        if qs.get("session"):
            candidate = qs["session"][0]
        else:
            path_part = unquote(parsed.path or "").strip("/")
            if path_part:
                candidate = path_part.split("/")[-1]
            elif parsed.netloc and parsed.netloc.lower() != "open":
                candidate = unquote(parsed.netloc)
            else:
                return ""
    else:
        candidate = unquote(text)

    candidate = candidate.strip()
    if not candidate:
        return ""
    for suffix in (".sqlite3", ".md"):
        if candidate.lower().endswith(suffix):
            candidate = candidate[: -len(suffix)]
            break
    candidate = candidate.strip()
    if not candidate or "/" in candidate or "\\" in candidate or ".." in candidate:
        return ""
    return candidate


def parse_cli_args(argv) -> dict:
    """Parse TeamSub deep-link CLI flags without interfering with other flags."""
    result = {"register_only": False, "session": ""}
    args = list(argv or [])
    i = 0
    while i < len(args):
        arg = str(args[i])
        if arg == "--register-protocol":
            result["register_only"] = True
        elif arg in ("--open-url", "--open-session") and i + 1 < len(args):
            i += 1
            stem = parse_deep_link(args[i])
            if stem:
                result["session"] = stem
        elif arg.startswith("--open-url="):
            stem = parse_deep_link(arg.split("=", 1)[1])
            if stem:
                result["session"] = stem
        elif arg.startswith("--open-session="):
            stem = parse_deep_link(arg.split("=", 1)[1])
            if stem:
                result["session"] = stem
        elif arg.lower().startswith(f"{PROTOCOL_SCHEME}://"):
            stem = parse_deep_link(arg)
            if stem:
                result["session"] = stem
        i += 1
    return result


def build_protocol_command(executable=None, script=None, frozen=None) -> str:
    """Return the Windows shell open command registered under HKCU\\Software\\Classes\\teamsub."""
    is_frozen = getattr(sys, "frozen", False) if frozen is None else bool(frozen)
    exe = str(Path(executable or sys.executable).resolve())
    if is_frozen:
        return f'"{exe}" --open-url "%1"'
    script_path = str(Path(script or (Path(__file__).resolve().parent / "teamsub.py")).resolve())
    return f'"{exe}" "{script_path}" --open-url "%1"'


def register_url_protocol(executable=None, script=None, frozen=None) -> bool:
    """Register `teamsub://` under HKCU\\Software\\Classes\\teamsub (no admin needed)."""
    if os.name != "nt":
        return False
    try:
        import winreg
    except ImportError:
        return False

    cmd = build_protocol_command(executable=executable, script=script, frozen=frozen)
    exe = str(Path(executable or sys.executable).resolve())
    base = rf"Software\Classes\{PROTOCOL_SCHEME}"
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base) as key:
            winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "URL:TeamSub Protocol")
            winreg.SetValueEx(key, "URL Protocol", 0, winreg.REG_SZ, "")
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{base}\DefaultIcon") as key:
            winreg.SetValueEx(key, "", 0, winreg.REG_SZ, f'"{exe}",0')
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{base}\shell\open\command") as key:
            winreg.SetValueEx(key, "", 0, winreg.REG_SZ, cmd)
        return True
    except OSError:
        return False


def find_session_by_stem(caption_dir, stem, list_sessions_fn):
    """Find a Session matching `stem` inside `caption_dir`."""
    norm = parse_deep_link(stem)
    if not norm:
        return None
    sessions, _errors = list_sessions_fn(caption_dir)
    target = norm.casefold()
    for s in sessions:
        if s.path.stem.casefold() == target:
            return s
    return None


class IPCServer:
    """Lightweight loopback TCP listener for single-instance deep-link handoff."""

    def __init__(self, ipc_file: Path, on_message):
        self.ipc_file = Path(ipc_file)
        self.on_message = on_message
        self.token = secrets.token_hex(16)
        self.port = 0
        self._sock = None
        self._stop = threading.Event()
        self._thread = None

    def start(self) -> int:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(8)
        sock.settimeout(0.5)
        self._sock = sock
        self.port = sock.getsockname()[1]

        self.ipc_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {"port": self.port, "token": self.token, "pid": os.getpid()}
        tmp = self.ipc_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(tmp, self.ipc_file)

        self._thread = threading.Thread(target=self._serve, name="TeamSub-IPC", daemon=True)
        self._thread.start()
        return self.port

    def _serve(self):
        while not self._stop.is_set() and self._sock is not None:
            try:
                conn, _addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                with conn:
                    conn.settimeout(2.0)
                    raw = b""
                    while len(raw) < 65536 and b"\n" not in raw:
                        chunk = conn.recv(4096)
                        if not chunk:
                            break
                        raw += chunk
                    msg = json.loads(raw.decode("utf-8", errors="replace").strip() or "{}")
                    if not isinstance(msg, dict) or msg.get("token") != self.token:
                        conn.sendall(b'{"ok":false}\n')
                        continue
                    try:
                        self.on_message(msg)
                        conn.sendall(b'{"ok":true}\n')
                    except Exception:
                        conn.sendall(b'{"ok":false}\n')
            except Exception:
                pass

    def stop(self):
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        try:
            if self.ipc_file.exists():
                data = json.loads(self.ipc_file.read_text(encoding="utf-8"))
                if data.get("pid") == os.getpid():
                    self.ipc_file.unlink()
        except Exception:
            pass


def send_ipc_command(ipc_file: Path, payload: dict, timeout: float = 1.5) -> bool:
    """Send a JSON command to a running TeamSub IPCServer. Returns True if acknowledged."""
    path = Path(ipc_file)
    if not path.exists():
        return False
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
        port = int(info.get("port") or 0)
        token = str(info.get("token") or "")
        if port <= 0 or not token:
            return False
    except Exception:
        return False

    body = dict(payload or {})
    body["token"] = token
    wire = (json.dumps(body, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(wire)
            resp = b""
            while len(resp) < 4096 and b"\n" not in resp:
                chunk = sock.recv(1024)
                if not chunk:
                    break
                resp += chunk
        parsed = json.loads(resp.decode("utf-8", errors="replace").strip() or "{}")
        return bool(parsed.get("ok"))
    except OSError:
        return False
    except Exception:
        return False
