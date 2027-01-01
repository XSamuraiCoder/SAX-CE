#!/usr/bin/env python3
"""SAX-CE bridge: chat on Cemetech SAX from a TI-84 Plus CE (or Plus) over USB.

By default the bridge signs in to SAX itself, over XMPP (Cemetech's chat
server, wss://xmpp.cemetech.net/ws), with your Cemetech account:

    calculator --USB serial--> this bridge --XMPP--> SAX

Or, with network "irc", it joins #cemetech on EFnet, which Cemetech's bot
(saxjax) relays to SAX, under the calculator's nickname.

Calculator protocol, one line each way:
    calc -> PC   "H <nick>"  hello      "M <text>"  say something
    PC -> calc   "M <nick>\\t<text>"  chat   "S <text>"  status   "R"  please say hello

One file, standard library plus pyserial (the window offers to install it).
    python saxce.py                       the window
    python saxce.py --cli --jid yourname  in a terminal (asks for the password)
    python saxce.py --cli --network irc [--server irc.efnet.org] [--channel #cemetech]
"""

from __future__ import annotations

import argparse
import errno
import base64
import hashlib
import json
import os
import queue
import subprocess
import re
import select
import socket
import ssl
import sys
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from http.cookiejar import CookieJar
from pathlib import Path
from urllib import error as urllib_error
from urllib import parse as urllib_parse
from urllib import request as urllib_request
from urllib.parse import urlsplit
from xml.sax.saxutils import escape, quoteattr


try:
    import serial
    import serial.tools.list_ports
except ImportError:  # the window offers to install it
    serial = None

try:
    import tkinter as tk
    from tkinter import messagebox, ttk
except ImportError:  # the terminal version works without it
    tk = None

# USB IDs a calculator running SAXCE shows up as: the generic CDC-ACM ID
# (srldrvce, TIpy-asm) and TI's own.
CALC_USB_IDS = {(0x16C0, 0x05E1), (0x0451, 0xE008)}

NICK_MAX = 8        # the calculator's limit
NICKLEN = 9         # EFnet's
WHO_MAX = 15
TEXT_MAX = 200
MAX_PENDING = 20

CONFIG = Path(os.environ.get("APPDATA") or Path.home() / ".config") / "SAX-CE" / "bridge.json"
DEFAULTS = {"network": "xmpp", "jid": "", "xmpp_url": "wss://xmpp.cemetech.net/ws", "room": "",
            "chat_name": "",
            "server": "irc.efnet.org", "irc_port": 6667, "tls": False, "channel": "#cemetech",
            "port": "", "last_nick": "", "extra_usb_ids": [], "bridge_jids": [],
            "sax_params": {}}


# ---------------------------------------------------------------- text helpers

def ascii_clean(s: str, limit: int) -> str:
    """Printable ASCII only (the calculator's font), cut to limit."""
    out = []
    for c in s:
        if len(out) >= limit:
            break
        out.append(c if " " <= c <= "~" else " " if c == "\t" else "?")
    return "".join(out)


def _nick_ok(c: str, first: bool) -> bool:
    return c.isascii() and (c.isalpha() or c in "[]\\`_^{|}" or (not first and (c.isdigit() or c == "-")))


def calc_nick(s: str) -> str:
    """A nickname as the calculator keeps it: allowed characters, cut to 8."""
    out = ""
    for c in s:
        if len(out) == NICK_MAX:
            break
        if _nick_ok(c, not out):
            out += c
    return out


def irc_nick(nick: str, attempt: int = 0) -> str:
    """A nick IRC accepts, as close to the calculator's as possible; attempt > 0 adds a digit."""
    base = "".join(c for i, c in enumerate(nick) if _nick_ok(c, i == 0)) or "ceuser"
    if attempt == 0:
        return base[:NICKLEN]
    tail = str(attempt)
    return base[:NICKLEN - len(tail)] + tail


def strip_formatting(text: str) -> str:
    """Remove mIRC colour/bold/underline codes."""
    text = re.sub(r"\x03(\d{1,2}(,\d{1,2})?)?", "", text)
    return re.sub(r"[\x02\x0f\x16\x1d\x1f]", "", text)


def unwrap_relay(sender: str, text: str) -> tuple[str, str]:
    """SAX users relayed by the bot ("saxjax") show under their own name."""
    if sender.lower() not in ("saxjax", "sax"):
        return sender, text
    t = text
    if t.startswith("(") and ") " in t:
        t = t.split(") ", 1)[1]
    for open_, close in (("[", "] "), ("<", "> ")):
        if t.startswith(open_):
            i = t.find(close, 1)
            if i > 1 and " " not in t[1:i]:
                return t[1:i], t[i + len(close):]
    return sender, text


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    try:
        cfg.update({k: v for k, v in json.loads(CONFIG.read_text(encoding="utf-8")).items() if k in DEFAULTS})
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg: dict) -> None:
    try:
        CONFIG.parent.mkdir(parents=True, exist_ok=True)
        CONFIG.write_text(json.dumps({k: cfg[k] for k in DEFAULTS}, indent=2), encoding="utf-8")
    except OSError:
        pass


def list_ports(extra_ids=()) -> list[tuple[str, str, bool]]:
    """(device, description, looks like a calculator) for each serial port."""
    if serial is None:
        return []
    ids = CALC_USB_IDS | {tuple(x) for x in extra_ids}
    out = []
    for p in serial.tools.list_ports.comports():
        is_calc = (p.vid, p.pid) in ids
        out.append((p.device, p.description or p.device, is_calc))
    return sorted(out, key=lambda x: (not x[2], x[0]))


# ------------------------------------------- SAX web client logic (sax.js), ported
# The SAX web app on cemetech.net (the sax.js bundle) is a React client over
# Strophe. This is the part of it a bridge needs to agree with, in Python:
# how it gets its credentials (the website hands out the XMPP JID and a
# server-issued password at /_sax/connection_params -- the forum password
# itself is not accepted), its message model, how a MUC stanza becomes a
# message (XEP-0033 "ofrom" addressing for bridges, delay stamps for backlog,
# the XML entities it decodes by hand), and how bridge lines are shown.
# In the minified bundle: ai -> Message, Sf -> parse_muc_message,
# Xc -> display_name, bf/wf -> sax_connection_params,
# ir/or/ar -> SAX_ENTITY_RE/SAX_ENTITIES/sax_decode_entities.

SAX_SITE = "https://www.cemetech.net"

# the web client refuses messages of 384 characters or more ("Message too long")
SAX_MAX_MESSAGE = 384

SAX_RECEIVED, SAX_SENT, SAX_ERROR, SAX_NOTICE = "received", "sent", "error", "notice"

# the entities it decodes in message bodies
SAX_ENTITY_RE = re.compile("&(?:amp|#38|lt|#60|gt|#62|apos|#39|quot|#34);")
SAX_ENTITIES = {"&amp;": "&", "&#38;": "&", "&lt;": "<", "&#60;": "<",
                "&gt;": ">", "&#62;": ">", "&apos;": "'", "&#39;": "'",
                "&quot;": '"', "&#34;": '"'}

# a bridge's line is "[Origin] [nick] the message"
SAX_BRIDGE_LINE_RE = re.compile(r"^(\[[\s\S]\]) \[([\s\S]*?)\] ([\s\S]*)")

# XEP-0202 delay stamps, which dayjs parsed for the web client
SAX_STAMP_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[Tt ](\d{2}:\d{2}:\d{2})(\.\d+)?"
                          r"(?:[Zz]|([+-]\d{2}):?(\d{2}))?$")


def sax_decode_entities(text: str) -> str:
    """Undo the escaping XMPP bodies carry, as the web client does."""
    return SAX_ENTITY_RE.sub(lambda m: SAX_ENTITIES[m.group(0)], text)


def sax_bare_jid(jid: str) -> str:
    return jid.partition("/")[0]


def sax_resource(jid: str) -> str:
    return jid.rpartition("/")[2]


def sax_parse_stamp(stamp: str) -> datetime:
    """A delay stamp ("2026-11-15T18:20:31Z") as a UTC datetime."""
    m = SAX_STAMP_RE.match(stamp or "")
    if not m:
        raise ValueError(f"not a timestamp: {stamp!r}")
    date, clock, frac, off_h, off_m = m.groups()
    micro = int(float(frac or "0") * 1_000_000)
    dt = datetime.fromisoformat(f"{date}T{clock}.{micro:06d}")
    if off_h is None:
        return dt.replace(tzinfo=timezone.utc)
    sign = -1 if off_h.startswith("-") else 1
    return (dt - timedelta(seconds=sign * (int(off_h) * 60 + int(off_m)) * 60)
            ).replace(tzinfo=timezone.utc)


@dataclass
class SaxMessage:
    """One line of chat, as the web client's `ai` class keeps it."""

    id: str
    sender_jid: str
    text: str
    timestamp: datetime
    may_notify: bool
    display_class: str
    is_highlighted: bool = field(default=False, compare=False)
    from_bridge: bool = field(default=False)

    @property
    def nick(self) -> str:
        """Who said it, as the room shows it."""
        return sax_resource(self.sender_jid)


def sax_parse_muc_message(el: ET.Element, own_jid: str, bridge_jids=()) -> SaxMessage | None:
    """A groupchat stanza as a SaxMessage, or None if it carries no body.

    `el` is the <message> element, `own_jid` the account's bare JID and
    `bridge_jids` the bare JIDs of bridges (the server lists them in its
    connection parameters), whose messages are marked from_bridge.
    """
    msg_id = el.get("id") or uuid.uuid4().hex
    err = next((c for c in el if c.tag.rsplit("}", 1)[-1] == "error"), None)
    if err is not None:
        text = "XMPP error: " + ET.tostring(err, encoding="unicode")
        return SaxMessage(msg_id, err.get("by", ""), text, datetime.now(timezone.utc),
                          False, SAX_ERROR)
    # a bridge posting for someone else names them with XEP-0033 addressing:
    # the real sender's bare JID in "ofrom", the room occupant in "from"
    ofrom = ""
    for addresses in el:
        if addresses.tag.rsplit("}", 1)[-1] != "addresses":
            continue
        for address in addresses:
            if address.get("type") == "ofrom":
                ofrom = address.get("jid", "")
    if ofrom:
        sender = sax_bare_jid(ofrom) + "/" + sax_resource(el.get("from", ""))
    else:
        sender = el.get("from", "")
    sender_bare = sax_bare_jid(sender)
    delayed = False
    timestamp = datetime.now(timezone.utc)
    for delay in el:
        if delay.tag.rsplit("}", 1)[-1] == "delay":
            delayed = True
            try:
                timestamp = sax_parse_stamp(delay.get("stamp", ""))
            except ValueError:
                pass
    body = next((c for c in el if c.tag.rsplit("}", 1)[-1] == "body"), None)
    if body is None or not (body.text or ""):
        return None
    return SaxMessage(id=msg_id, sender_jid=sender, text=sax_decode_entities(body.text),
                      timestamp=timestamp, may_notify=not delayed and sender_bare != own_jid,
                      display_class=SAX_RECEIVED, from_bridge=sender_bare in set(bridge_jids))


def sax_display_name(message: SaxMessage) -> tuple[str, str]:
    """(who to show, text) for a message, as the web client renders it.

    Bridge messages ("[I] [akhil] hi") show as "[I] akhil"; everyone
    else by their room nick.
    """
    if message.from_bridge:
        m = SAX_BRIDGE_LINE_RE.match(message.text)
        if m:
            return f"{m.group(1)} {m.group(2)}", m.group(3)
    return message.nick, message.text


def sax_connection_params(user: str, password: str) -> dict:
    """Log in to the Cemetech website and fetch the SAX connection parameters
    (the web client's /_sax/connection_params). The server hands out the XMPP
    JID and password to sign in with, the room, the room nickname, the
    highlight pattern, and the bridge JIDs. The forum password itself is only
    for the website; the XMPP server won't take it."""
    class NoRedirect(urllib_request.HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None  # look at each answer ourselves (the web client fetches with redirect: "error")

    opener = urllib_request.build_opener(urllib_request.HTTPCookieProcessor(CookieJar()), NoRedirect())
    opener.addheaders = [("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                                        "Chrome/130.0 Safari/537.36")]

    def fetch(url: str, data: bytes | None = None) -> tuple[int, str]:
        try:
            with opener.open(url, data, timeout=20) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except urllib_error.HTTPError as e:  # 3xx land here too, with redirects off
            return e.code, ""

    try:
        fetch(f"{SAX_SITE}/forum/login.php")  # the session cookie phpBB wants before a POST
        data = urllib_parse.urlencode({"username": user, "password": password, "login": "Login",
                                       "autologin": "", "redirect": ""}).encode()
        code, _ = fetch(f"{SAX_SITE}/forum/login.php", data)
        if code >= 400:
            raise ConnectionError(f"the website's sign-in page answered {code}")
        code, body = fetch(f"{SAX_SITE}/_sax/connection_params")
    except (urllib_error.URLError, OSError) as e:
        if isinstance(e, ConnectionError):
            raise
        raise ConnectionError(f"can't reach cemetech.net ({getattr(e, 'reason', e)})") from e
    if code in (301, 302, 303, 307, 308):
        raise ConnectionError("the website didn't sign you in (check the username and password)")
    if code != 200:
        raise ConnectionError(f"{SAX_SITE}/_sax/connection_params answered {code}")
    try:
        params = json.loads(body)
    except ValueError:
        raise ConnectionError("the website didn't sign you in (check the account and password)") from None
    if not isinstance(params, dict) or not params.get("jid"):
        raise ConnectionError("the server didn't hand out connection parameters")
    return params


# ------------------------------------------------- SAX over XMPP (WebSocket)

NS_FRAMING = "urn:ietf:params:xml:ns:xmpp-framing"
NS_SASL = "urn:ietf:params:xml:ns:xmpp-sasl"
NS_BIND = "urn:ietf:params:xml:ns:xmpp-bind"
NS_SESSION = "urn:ietf:params:xml:ns:xmpp-session"
NS_ITEMS = "http://jabber.org/protocol/disco#items"
NS_MUC = "http://jabber.org/protocol/muc"
NS_MUC_USER = "http://jabber.org/protocol/muc#user"
NS_PING = "urn:xmpp:ping"

SAX_ROOM = "sax-ng@conference.cemetech.net"   # the room Cemetech's own widget (sax.js) joins
HISTORY = 30                                   # what the widget asks for
PING_EVERY = 60          # seconds; the server drops idle connections
SILENCE_LIMIT = 150      # seconds with nothing from the server: the link is dead
SIGN_IN_ERRORS = {
    "not-authorized": "wrong username or password",
    "account-disabled": "the account is disabled",
    "credentials-expired": "the password has expired",
    "temporary-auth-failure": "the server couldn't check the password; try again later",
}


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def ns(tag: str) -> str:
    return tag[1:].split("}", 1)[0] if tag.startswith("{") else ""


def child(el, name: str, xmlns: str | None = None):
    for c in el:
        if local(c.tag) == name and (xmlns is None or ns(c.tag) == xmlns):
            return c
    return None


def items(el) -> list[str]:
    q = child(el, "query", NS_ITEMS)
    return [i.get("jid", "") for i in q] if q is not None else []


def clean_text(s: str) -> str:
    """Characters XML can carry, escaped."""
    s = "".join(c for c in s if c in "\t\n\r" or ord(c) >= 0x20 and not 0xD800 <= ord(c) <= 0xDFFF and ord(c) not in (0xFFFE, 0xFFFF))
    return escape(s)


# ---------------------------------------------------------------- WebSocket

class WsClient:
    """Just enough RFC 6455 for XMPP: text frames out (masked), text frames in."""

    def __init__(self, url: str, protocol: str = "xmpp", timeout: float = 20):
        u = urlsplit(url)
        secure = u.scheme == "wss"
        if u.scheme not in ("ws", "wss"):
            raise ValueError("the server address must start with wss://")
        if not secure and u.hostname not in ("localhost", "127.0.0.1"):
            raise ValueError("the server address must start with wss://, so the password is sent encrypted")
        host = u.hostname
        port = u.port or (443 if secure else 80)
        sock = socket.create_connection((host, port), timeout=timeout)
        if secure:
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
        key = base64.b64encode(os.urandom(16)).decode()
        path = (u.path or "/") + (f"?{u.query}" if u.query else "")
        sock.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
                      f"Sec-WebSocket-Protocol: {protocol}\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            data = sock.recv(4096)
            if not data:
                raise ConnectionError("the server closed the connection")
            head += data
            if len(head) > 65536:
                raise ConnectionError("bad answer from the server")
        head, self.buf = head.split(b"\r\n\r\n", 1)
        lines = head.decode("latin-1").split("\r\n")
        if " 101 " not in lines[0] + " ":
            raise ConnectionError(f"the server refused the WebSocket ({lines[0]})")
        want = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        headers = {k.strip().lower(): v.strip() for k, _, v in (l.partition(":") for l in lines[1:])}
        if headers.get("sec-websocket-accept") != want:
            raise ConnectionError("bad WebSocket handshake")
        sock.settimeout(None)
        self.sock = sock
        self.parts: list[bytes] = []
        self.closed = False

    def send(self, text: str) -> None:
        payload = text.encode("utf-8")
        n = len(payload)
        head = bytearray([0x81])
        if n < 126:
            head.append(0x80 | n)
        elif n < 65536:
            head += bytes([0x80 | 126]) + n.to_bytes(2, "big")
        else:
            head += bytes([0x80 | 127]) + n.to_bytes(8, "big")
        mask = os.urandom(4)
        self.sock.sendall(bytes(head) + mask + bytes(b ^ mask[i & 3] for i, b in enumerate(payload)))

    def poll(self, timeout: float) -> list[str] | None:
        """Text messages received within timeout; None once the connection is closed."""
        if self.closed:
            return None
        pending = isinstance(self.sock, ssl.SSLSocket) and self.sock.pending()
        if not pending:
            ready, _, _ = select.select([self.sock], [], [], timeout)
            if not ready:
                return self._frames()
        try:
            data = self.sock.recv(65536)
        except ssl.SSLWantReadError:
            return self._frames()
        if not data:
            self.closed = True
            return None
        self.buf += data
        return self._frames()

    def _frames(self) -> list[str] | None:
        out = []
        while len(self.buf) >= 2:
            b0, b1 = self.buf[0], self.buf[1]
            n = b1 & 0x7F
            off = 2
            if n == 126:
                if len(self.buf) < 4:
                    break
                n, off = int.from_bytes(self.buf[2:4], "big"), 4
            elif n == 127:
                if len(self.buf) < 10:
                    break
                n, off = int.from_bytes(self.buf[2:10], "big"), 10
            masked = b1 & 0x80
            if masked:
                off += 4
            if len(self.buf) < off + n:
                break
            payload = self.buf[off:off + n]
            if masked:
                mask = self.buf[off - 4:off]
                payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
            self.buf = self.buf[off + n:]
            op = b0 & 0x0F
            if op == 8:  # close
                self.closed = True
                break
            if op == 9:  # ping
                self._control(10, payload)
            elif op in (0, 1, 2):
                self.parts.append(payload)
                if b0 & 0x80:
                    out.append(b"".join(self.parts).decode("utf-8", "replace"))
                    self.parts = []
        if self.closed and not out:
            return None
        return out

    def _control(self, op: int, payload: bytes) -> None:
        mask = os.urandom(4)
        self.sock.sendall(bytes([0x80 | op, 0x80 | len(payload)]) + mask + bytes(b ^ mask[i & 3] for i, b in enumerate(payload)))

    def close(self) -> None:
        if not self.closed:
            try:
                self._control(8, b"")
            except OSError:
                pass
        self.closed = True
        try:
            self.sock.close()
        except OSError:
            pass


# ---------------------------------------------------------------- XMPP

class XmppSession:
    def __init__(self, url: str, jid: str, password: str, room: str, nick: str, on,
                 bridge_jids=()):
        self.url = url
        node, _, domain = jid.strip().partition("@")
        self.name = node                     # as typed, for the room nick
        self.node = node                     # sent as given, like Strophe does
        self.domain = domain or "cemetech.net"
        self.password = password
        self.bridge_jids = tuple(bridge_jids)  # bare JIDs of bridges, for from_bridge
        self.want_room = room.strip()
        self.want_nick = nick.strip() or self.name
        self.on = on
        self.ws: WsClient | None = None
        self.running = False
        self.pending: list[str] = []
        self.sent_ids: list[str] = []
        self.seq = 0
        self.delay = 5
        self.reconnect_at: float | None = None

    # ---- control ----

    def start(self) -> None:
        self.running = True
        self.delay = 5
        self._connect()

    def stop(self) -> None:
        if not self.running:
            return
        self.running = False
        if self.ws:
            try:
                if self.joined:
                    self._raw(f'<presence to={quoteattr(self.room + "/" + self.nick)} type="unavailable"/>')
                self._raw(f'<close xmlns="{NS_FRAMING}"/>')
            except OSError:
                pass
            self.ws.close()
            self.ws = None

    def say(self, text: str) -> None:
        text = text.replace("\r", " ").replace("\n", " ")
        if len(text) >= SAX_MAX_MESSAGE:  # the web client refuses 384 characters or more
            self.on.status("Message not sent: too long (more than 384 characters).")
            return
        if self.ws and self.joined and not self.pending:
            self._send_chat(text)
            return
        if len(self.pending) >= MAX_PENDING:
            self.on.status("Queue full; message dropped.")
            return
        self.pending.append(text)
        self.on.status(f"Queued; sends when joined ({len(self.pending)} waiting).")

    def step(self) -> None:
        """Call often: reads the connection, keeps it alive, reconnects."""
        now = time.monotonic()
        if not self.running:
            time.sleep(0.05)
            return
        if self.ws is None:
            if self.reconnect_at is not None and now >= self.reconnect_at:
                self._connect()
            else:
                time.sleep(0.05)
            return
        try:
            msgs = self.ws.poll(0.05)
        except OSError as e:
            return self._dropped(str(e))
        if msgs is None:
            return self._dropped(self.why or "connection closed")
        if msgs:
            self.last_rx = now
        for m in msgs:
            try:
                el = ET.fromstring(m)
            except ET.ParseError:
                continue
            self._handle(el)
            if self.ws is None:
                return
        if self.phase == "online":
            if self.joined and self.pending and now - self.last_flush >= 1:
                self._send_chat(self.pending.pop(0))
                self.last_flush = now
            if now - self.last_rx > SILENCE_LIMIT:
                return self._dropped("the server stopped answering")
            if now - self.last_ping >= PING_EVERY:
                self.last_ping = now
                self._iq("get", self.server_name, f'<ping xmlns="{NS_PING}"/>')

    # ---- connection ----

    def _connect(self) -> None:
        self.phase = "open"
        self.joined = False
        self.room = ""
        self.nick = self.want_nick
        self.nick_tries = 0
        self.iqs: dict[str, str] = {}
        self.why = ""
        self.started = self.last_rx = self.last_ping = self.last_flush = time.monotonic()
        self.server_name = self.domain
        host = urlsplit(self.url).hostname or self.url
        self.on.net("connecting", host)
        self.on.status(f"Connecting to {host}...")
        try:
            self.ws = WsClient(self.url)
        except (OSError, ValueError, ConnectionError) as e:
            if isinstance(e, ValueError):
                return self._fail(str(e))
            return self._dropped(str(e))
        self._raw(f'<open xmlns="{NS_FRAMING}" to={quoteattr(self.domain)} version="1.0"/>')

    def _dropped(self, why: str) -> None:
        if self.ws:
            self.ws.close()
        self.ws = None
        self.joined = False
        if not self.running:
            return
        if time.monotonic() - self.started > 120:
            self.delay = 5
        d = self.delay
        self.delay = min(self.delay * 2, 60)
        self.on.net("down", f"{why}; retrying in {d}s")
        self.on.status(f"SAX: {why}. Retrying in {d}s.")
        self.reconnect_at = time.monotonic() + d

    def _fail(self, text: str) -> None:
        """Give up: retrying wouldn't change anything (wrong password, no room)."""
        self.stop()
        self.on.net("down", text)
        self.on.status(text)
        self.on.failed(text)

    def _raw(self, xml: str) -> None:
        if self.ws:
            self.ws.send(xml)

    def _iq(self, kind: str, to: str, payload: str, purpose: str = "") -> str:
        self.seq += 1
        iq_id = f"sx{self.seq}"
        if purpose:
            self.iqs[iq_id] = purpose
        to_attr = f" to={quoteattr(to)}" if to else ""
        self._raw(f'<iq type="{kind}" id="{iq_id}"{to_attr}>{payload}</iq>')
        return iq_id

    # ---- stanzas ----

    def _handle(self, el) -> None:
        name = local(el.tag)
        if name == "open":
            self.server_name = el.get("from") or self.server_name  # the server's own name for itself
        elif name == "close":
            self.why = self.why or "the server closed the stream"
            self.ws.close()
        elif name == "features":
            if self.phase == "open":
                self._sign_in(el)
            elif self.phase == "restart":
                self.phase = "bind"
                self._iq("set", "", f'<bind xmlns="{NS_BIND}"><resource>saxce-{os.urandom(3).hex()}</resource></bind>', "bind")
        elif name == "success":
            self.phase = "restart"
            self._raw(f'<open xmlns="{NS_FRAMING}" to={quoteattr(self.domain)} version="1.0"/>')
        elif name == "failure":
            cond = next((local(c.tag) for c in el if local(c.tag) != "text"), "unknown error")
            self._fail(f"Sign-in failed: {SIGN_IN_ERRORS.get(cond, cond)}. Check the Cemetech username and password.")
        elif name == "error":
            text = child(el, "text")
            cond = next((local(c.tag) for c in el if local(c.tag) != "text"), "error")
            self.why = f"server error ({text.text if text is not None and text.text else cond})"
        elif name == "iq":
            self._handle_iq(el)
        elif name == "presence":
            self._handle_presence(el)
        elif name == "message":
            self._handle_message(el)

    def _sign_in(self, features) -> None:
        mechs = child(features, "mechanisms", NS_SASL)
        offered = [m.text.strip() for m in mechs if m.text] if mechs is not None else []
        if "PLAIN" not in offered:
            return self._fail("The server doesn't take password sign-in.")
        if not self.password:
            return self._fail("Type your password to sign in.")
        self.phase = "auth"
        self.on.net("connecting", "signing in")
        token = base64.b64encode(f"\0{self.node}\0{self.password}".encode("utf-8")).decode()
        self._raw(f'<auth xmlns="{NS_SASL}" mechanism="PLAIN">{token}</auth>')

    def _handle_iq(self, el) -> None:
        kind, iq_id = el.get("type"), el.get("id", "")
        if kind == "get" and child(el, "ping", NS_PING) is not None:
            self._raw(f'<iq type="result" id={quoteattr(iq_id)} to={quoteattr(el.get("from", self.server_name))}/>')
            return
        if kind in ("get", "set"):
            frm = el.get("from", "")
            self._raw(f'<iq type="error" id={quoteattr(iq_id)} to={quoteattr(frm)}>'
                      f'<error type="cancel"><service-unavailable xmlns="urn:ietf:params:xml:ns:xmpp-stanzas"/></error></iq>')
            return
        purpose = self.iqs.pop(iq_id, "")
        if purpose == "bind":
            if kind != "result":
                return self._dropped("couldn't bind a session")
            self._iq("set", "", f'<session xmlns="{NS_SESSION}"/>')  # older servers want it; harmless otherwise
            self._raw("<presence/>")
            self.phase = "online"
            if self.want_room:
                room = self.want_room if "@" in self.want_room else f"{self.want_room}@conference.{self.server_name}"
                self._join(room)
            else:
                self.on.net("connecting", "finding the SAX room")
                self._iq("get", self.server_name, f'<query xmlns="{NS_ITEMS}"/>', "services")
        elif purpose == "services":
            services = [j for j in items(el) if j.startswith("conference.") or "muc" in j.split(".")[0]]
            if not services:
                return self._join(SAX_ROOM)  # no room list: use the widget's room
            self.services = services
            self._iq("get", services[0], f'<query xmlns="{NS_ITEMS}"/>', "rooms")
        elif purpose == "rooms":
            rooms = items(el)
            pick = next((r for r in rooms if r.split("@")[0] == "sax-ng"), None) \
                or next((r for r in rooms if "sax" in r.split("@")[0].lower()), None) \
                or (rooms[0] if len(rooms) == 1 else None)
            if not pick:
                listing = ", ".join(r.split("@")[0] for r in rooms[:10]) or "none"
                self.on.status(f"No SAX room in the list ({listing}); trying {SAX_ROOM}.")
                return self._join(SAX_ROOM)
            self._join(pick)

    def _join(self, room: str) -> None:
        self.room = room
        self.on.net("connecting", f"joining {room.split('@')[0]}")
        self._raw(f'<presence to={quoteattr(room + "/" + self.nick)}>'
                  f'<x xmlns="{NS_MUC}"><history maxstanzas="{HISTORY}"/></x></presence>')

    def _handle_presence(self, el) -> None:
        frm = el.get("from", "")
        room, _, who = frm.partition("/")
        if room.lower() != self.room.lower():
            return
        if el.get("type") == "error":
            err = child(el, "error")
            cond = next((local(c.tag) for c in err if local(c.tag) != "text"), "error") if err is not None else "error"
            if cond == "conflict" and self.nick_tries < 9:
                self.nick_tries += 1
                base = self.want_nick
                self.nick = f"{base}{self.nick_tries}"
                self.on.status(f"The name {base} is in use in the room; trying {self.nick}.")
                self._join(self.room)
                return
            reasons = {"conflict": "that name is already in use", "not-authorized": "it needs a password",
                       "forbidden": "you're banned from it", "item-not-found": "there's no room by that name",
                       "registration-required": "it's members-only", "not-acceptable": "the room won't take that name"}
            return self._fail(f"Can't join {room.split('@')[0]} as {self.nick}: {reasons.get(cond, cond)}.")
        x = child(el, "x", NS_MUC_USER)
        codes = {s.get("code") for s in x if local(s.tag) == "status"} if x is not None else set()
        if "110" in codes and not self.joined:
            self.joined = True
            self.nick = who
            self.on.net("joined", f"SAX as {who}")
            self.on.status(f"Joined SAX as {who}.")

    def _handle_message(self, el) -> None:
        if el.get("type") != "groupchat":
            return
        room = el.get("from", "").partition("/")[0]
        if room.lower() != self.room.lower():
            return
        msg = sax_parse_muc_message(el, f"{self.node}@{self.domain}", self.bridge_jids)
        if msg is None:
            return
        if msg.display_class == SAX_ERROR:
            self.on.status(msg.text)  # the room itself reported a problem
            return
        if msg.id in self.sent_ids:
            return  # the room echoing our own message back
        who = msg.nick
        if not who:
            return
        self.on.chat(who, msg.text, who == self.nick)

    def _send_chat(self, text: str) -> None:
        self.seq += 1
        msg_id = f"sx{self.seq}"
        self.sent_ids = (self.sent_ids + [msg_id])[-50:]
        self._raw(f'<message to={quoteattr(self.room)} type="groupchat" id="{msg_id}"><body>{clean_text(text)}</body></message>')
        self.on.chat(self.nick, text, True)


# ---------------------------------------------------------------- the bridge

class Bridge:
    """Calculator <-> IRC. Runs on its own thread; reports through on_event(kind, *args):

        ("log", text) ("status", text) ("chat", nick, text, mine)
        ("calc", state, detail)   state: "off", "linked", "ok"
        ("net", state, detail)    state: "off", "connecting", "joined", "down"
    """

    def __init__(self, cfg: dict, on_event=print, open_serial=None, password: str = "",
                 fetch_params=None):
        self.cfg = cfg
        self.password = password  # memory only, never saved
        self.fetch_params = fetch_params or sax_connection_params
        self.xmpp: XmppSession | None = None
        self.on_event = on_event
        self.open_serial = open_serial or self._open_serial
        self.commands: queue.Queue = queue.Queue()
        self.thread: threading.Thread | None = None
        self.stopping = threading.Event()
        # calculator
        self.ser = None
        self.calc_buf = b""
        self.greeted = False
        self.nick = ""
        self.last_ask = 0.0
        self.next_scan = 0.0
        self.want_serial = True
        # IRC
        self.sock = None
        self.irc_buf = b""
        self.irc_running = False
        self.irc_nick_now = ""
        self.current = ""
        self.attempt = 0
        self.joined = False
        self.pending: list[str] = []
        self.last_flush = 0.0
        self.delay = 5
        self.started = 0.0
        self.reconnect_at = None
        self.early_nick = ""

    # ---- control (from any thread) ----

    def start(self) -> None:
        if self.thread and self.thread.is_alive():
            return
        self.stopping.clear()
        self.thread = threading.Thread(target=self._run, name="saxce-bridge", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stopping.set()
        if self.thread:
            self.thread.join(timeout=3)

    def say(self, text: str) -> None:
        """Something typed on the PC, sent as the calculator's user."""
        self.commands.put(("say", text))

    def connect_serial(self, port: str = "") -> None:
        """Open a port ("" = find the calculator by its USB ID)."""
        self.commands.put(("serial", port))

    def disconnect_serial(self) -> None:
        self.commands.put(("serial-off", ""))

    # ---- the loop ----

    def emit(self, *ev) -> None:
        try:
            self.on_event(*ev)
        except Exception:  # a broken UI shouldn't stop the bridge
            pass

    def _run(self) -> None:
        self.emit("log", "Waiting for the calculator (run SAXCE and plug it in)...")
        n = calc_nick(self.cfg.get("last_nick", ""))
        if self.cfg.get("network") == "xmpp":
            self._xmpp_start()
        elif n:
            # IRC takes a while to sign on to, so start now as the last nick
            self.early_nick = n
            self.emit("log", f"Signing on early as {n} (last used nick).")
            self._irc_start(n)
        try:
            while not self.stopping.is_set():
                self._commands()
                self._serial_step()
                if self.xmpp:
                    self.xmpp.step()
                else:
                    self._irc_step()
        finally:
            if self.xmpp:
                self.xmpp.stop()
            self._irc_stop()
            self._serial_close(None)
            self.emit("net", "off", "")
            self.emit("log", "Bridge stopped.")

    def _commands(self) -> None:
        while True:
            try:
                cmd, arg = self.commands.get_nowait()
            except queue.Empty:
                return
            if cmd == "say":
                self._pc_say(arg)
            elif cmd == "serial":
                self._serial_close(None)
                self.cfg["port"] = arg
                self.want_serial = True
                self.next_scan = 0
            elif cmd == "serial-off":
                self.want_serial = False
                self._serial_close("Calculator disconnected (by you).")

    # ---- calculator ----

    def _open_serial(self, device: str):
        s = serial.Serial(device, 115200, timeout=0, write_timeout=1)
        try:
            s.dtr = True
        except (OSError, serial.SerialException):
            pass
        return s

    def _find_port(self) -> str:
        if self.cfg.get("port"):
            return self.cfg["port"]
        for device, _desc, is_calc in list_ports(self.cfg.get("extra_usb_ids", [])):
            if is_calc:
                return device
        return ""

    def _serial_step(self) -> None:
        now = time.monotonic()
        if self.ser is None:
            if self.want_serial and now >= self.next_scan:
                self.next_scan = now + 1.0
                device = self._find_port()
                if device:
                    try:
                        self.ser = self.open_serial(device)
                    except Exception as e:  # busy, unplugged, no permission
                        if getattr(e, "errno", None) == errno.EACCES and sys.platform.startswith("linux"):
                            self.emit("calc", "off", f"no permission to open {device}")
                            self.emit("log", "Fix: sudo usermod -aG dialout $USER, then log out and back in.")
                        else:
                            self.emit("calc", "off", f"can't open {device}: {e}")
                        return
                    self.greeted = False
                    self.calc_buf = b""
                    self.last_ask = 0
                    self.emit("calc", "linked", device)
                    self.emit("log", f"Calculator linked on {device}.")
            return
        # until the calculator says hello, ask it to (its own hello is often
        # sent before the port opens, and lost)
        if not self.greeted and now - self.last_ask >= 0.5:
            self._calc_write("\nR")  # the newline ends any half line left on it
            self.last_ask = now
        try:
            data = self.ser.read(4096)
        except Exception:
            self._serial_close("Calculator unplugged.")
            return
        if data:
            self.calc_buf += data
            while b"\n" in self.calc_buf:
                raw, self.calc_buf = self.calc_buf.split(b"\n", 1)
                self._calc_line(raw.decode("ascii", "replace").rstrip("\r"))
            if len(self.calc_buf) > 1000:
                self.calc_buf = b""

    def _serial_close(self, why: str | None) -> None:
        if self.ser is None:
            return
        try:
            self.ser.close()
        except Exception:
            pass
        self.ser = None
        self.greeted = False
        self.next_scan = time.monotonic() + 1.0
        self.emit("calc", "off", "not connected")
        if why:
            self.emit("log", why)

    def _calc_write(self, line: str) -> None:
        if self.ser is None:
            return
        try:
            self.ser.write((line + "\n").encode("ascii", "replace"))
        except Exception:
            self._serial_close("Calculator unplugged.")

    def _calc_line(self, line: str) -> None:
        kind, _, body = line.partition(" ")
        if not body:
            return
        if kind == "H":
            n = calc_nick(body) or ascii_clean(body.replace(" ", ""), WHO_MAX)
            if not n:
                return
            first = not self.nick
            self.greeted = True
            self.nick = n
            self.emit("calc", "ok", n)
            self.emit("log", f"[calc] hello from {n}")
            if self.cfg.get("last_nick") != n:
                self.cfg["last_nick"] = n
                save_config(self.cfg)
            if self.xmpp:
                pass  # SAX uses the account's name, not the calculator's
            elif not self.irc_running:
                self._irc_start(n)
            elif not (first and n == self.early_nick):  # signed on early as the same nick
                self._irc_set_nick(n)
        elif kind == "M":
            text = ascii_clean(body, TEXT_MAX).strip()
            if text:
                self._net_say(text)

    def _status(self, text: str) -> None:
        self.emit("status", text)
        self._calc_write("S " + ascii_clean(text, TEXT_MAX))

    def _chat(self, who: str, text: str, mine: bool) -> None:
        self.emit("chat", who, text, mine)
        if not mine:
            self._calc_write(f"M {ascii_clean(who, WHO_MAX)}\t{ascii_clean(text, TEXT_MAX)}")

    def _pc_say(self, raw: str) -> None:
        text = ascii_clean(re.sub(r"[\r\n]+", " ", raw).strip(), TEXT_MAX)
        if not text:
            return
        if self.xmpp:
            self._calc_write(f"M {ascii_clean(self.xmpp.nick, WHO_MAX)}\t{text}")
            self.xmpp.say(text)
            return
        if not self.nick:
            self.emit("log", "The calculator hasn't connected yet; nothing to send as.")
            return
        self._calc_write(f"M {self.nick}\t{text}")
        self._irc_say(text)

    # ---- SAX over XMPP ----

    def _net_say(self, text: str) -> None:
        if self.xmpp:
            self.xmpp.say(text)
        else:
            self._irc_say(text)

    def _xmpp_start(self) -> None:
        jid = self.cfg.get("jid", "").strip()
        if "@" not in jid:
            jid = f"{jid}@cemetech.net" if jid else ""
        if not jid or not self.password:
            self.emit("net", "down", "no account")
            self._status("Type your Cemetech username and password.")
            return
        # the XMPP server doesn't take the forum password: like the web client,
        # use the credentials the website hands out. They can be pasted into
        # "sax_params" in the settings file (the site's bot protection may not
        # let this script fetch them itself); otherwise sign in to the website.
        password = self.password
        room = self.cfg.get("room", "")
        chat_name = self.cfg.get("chat_name", "")
        bridge_jids = self.cfg.get("bridge_jids", [])
        params = self.cfg.get("sax_params") or {}
        if not params.get("jid"):
            try:
                params = self.fetch_params(jid.partition("@")[0], self.password)
            except Exception as e:
                self.emit("log", f"Couldn't get SAX's connection parameters ({e}); "
                                 "trying the password as typed.")
                params = {}
        if params:
            jid = params.get("jid") or jid
            password = params.get("password") or password
            room = room or params.get("room", "")
            chat_name = chat_name or params.get("nickname", "")
            bridge_jids = params.get("bridgeJids") or bridge_jids
        ws_url = params.get("ws") or self.cfg.get("xmpp_url") or DEFAULTS["xmpp_url"]
        if ws_url.startswith("/"):
            ws_url = "wss://www.cemetech.net" + ws_url
        bridge = self

        class On:
            def status(self, text):
                bridge._status(text)

            def net(self, state, detail):
                bridge.emit("net", state, detail)

            def chat(self, nick, text, mine):
                bridge._chat(nick, text, mine)

            def failed(self, text):
                bridge.emit("log", text)

        self.xmpp = XmppSession(ws_url, jid, password,
                                room, chat_name, On(), bridge_jids=bridge_jids)
        self.xmpp.start()

    # ---- IRC ----

    def _irc_start(self, nick: str) -> None:
        self.irc_running = True
        self.irc_nick_now = nick
        self.pending = []
        self.delay = 5
        self._irc_connect()

    def _irc_connect(self) -> None:
        self.joined = False
        self.current = ""
        self.attempt = 0
        self.started = time.monotonic()
        self.reconnect_at = None
        host, port = self.cfg["server"], int(self.cfg["irc_port"])
        self.emit("net", "connecting", f"{host}:{port}")
        self._status(f"Connecting to {host}...")
        try:
            sock = socket.create_connection((host, port), timeout=20)
            if self.cfg.get("tls"):
                sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
            sock.setblocking(False)
        except OSError as e:
            self._irc_closed(str(e))
            return
        self.sock = sock
        self.irc_buf = b""
        self._irc_send(f"NICK {irc_nick(self.irc_nick_now)}")
        self._irc_send("USER saxce 0 * :SAX-CE TI-84 Plus CE bridge")

    def _irc_send(self, line: str) -> None:
        if self.sock is None:
            return
        line = line.replace("\r", "").replace("\n", " ")  # one message, one IRC line
        try:
            self.sock.setblocking(True)
            self.sock.sendall((line + "\r\n").encode("utf-8", "replace"))
            self.sock.setblocking(False)
        except OSError as e:
            self._irc_closed(str(e))

    def _irc_closed(self, why: str) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None
        self.joined = False
        if not self.irc_running:
            return
        if time.monotonic() - self.started > 120:
            self.delay = 5  # a long session that drops starts the backoff over
        d = self.delay
        self.delay = min(self.delay * 2, 60)
        self.emit("net", "down", f"{why}; retrying in {d}s")
        self._status(f"IRC: {why}. Retrying in {d}s.")
        self.reconnect_at = time.monotonic() + d

    def _irc_stop(self) -> None:
        if not self.irc_running:
            return
        if self.sock is not None:
            self._irc_send("QUIT :SAX-CE bridge closing")
        self.irc_running = False
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None
        self.joined = False

    def _irc_set_nick(self, nick: str) -> None:
        self.irc_nick_now = nick
        self.attempt = 0
        self._irc_send(f"NICK {irc_nick(nick)}")

    def _irc_say(self, text: str) -> None:
        if not self.irc_running:
            self._status("Not connected to IRC yet; message not sent.")
            return
        if self.joined and not self.pending:
            self._irc_send(f"PRIVMSG {self.cfg['channel']} :{text}")
            self._chat(self.current, text, True)
            return
        if len(self.pending) >= MAX_PENDING:
            self._status("Queue full; message dropped.")
            return
        self.pending.append(text)
        self._status(f"Queued; sends when joined ({len(self.pending)} waiting).")

    def _irc_step(self) -> None:
        now = time.monotonic()
        if self.irc_running and self.sock is None:
            if self.reconnect_at is not None and now >= self.reconnect_at:
                self._irc_connect()
            time.sleep(0.05)
            return
        if self.sock is None:
            time.sleep(0.05)
            return
        # queued messages go about one a second, so it isn't seen as a flood
        if self.joined and self.pending and now - self.last_flush >= 1:
            text = self.pending.pop(0)
            self._irc_send(f"PRIVMSG {self.cfg['channel']} :{text}")
            self._chat(self.current, text, True)
            self.last_flush = now
        try:
            ready, _, _ = select.select([self.sock], [], [], 0.05)
        except (OSError, ValueError):
            self._irc_closed("connection lost")
            return
        if not ready:
            return
        try:
            data = self.sock.recv(4096)
        except ssl.SSLWantReadError:
            return
        except OSError as e:
            self._irc_closed(str(e))
            return
        if not data:
            self._irc_closed("connection closed")
            return
        self.irc_buf += data
        while b"\r\n" in self.irc_buf:
            raw, self.irc_buf = self.irc_buf.split(b"\r\n", 1)
            self._irc_line(raw.decode("utf-8", "replace"))

    def _irc_line(self, line: str) -> None:
        prefix = ""
        if line.startswith(":"):
            prefix, _, line = line[1:].partition(" ")
        sender = prefix.split("!", 1)[0]
        cmd, _, rest = line.partition(" ")
        ch = self.cfg["channel"]
        if cmd == "PING":
            self._irc_send(f"PONG {rest}")
        elif cmd == "NOTICE" and "Checking Ident" in rest:
            self._status("Signing on (the server checks ident; ~15s)...")
        elif cmd == "001":
            self.current = rest.split(" ", 1)[0]
            if self.current.lower() != self.irc_nick_now.lower():
                self._status(f"Your nick {self.irc_nick_now} was taken; using {self.current}.")
            self.emit("net", "connecting", f"joining {ch}")
            self._irc_send(f"JOIN {ch}")
        elif cmd in ("432", "433", "436"):
            self.attempt += 1
            if self.attempt > 9:
                self._status("No free IRC nick; pick another nickname on the calculator.")
            else:
                self._irc_send(f"NICK {irc_nick(self.irc_nick_now, self.attempt)}")
        elif cmd == "NICK" and sender.lower() == self.current.lower():
            self.current = rest.lstrip(":")
        elif cmd in ("471", "473", "474", "475", "403", "405"):
            reason = rest.split(" :", 1)[1] if " :" in rest else rest
            self.emit("net", "down", f"can't join {ch}: {reason}")
            self._status(f"Can't join {ch}: {reason}")
        elif cmd == "JOIN" and sender.lower() == self.current.lower():
            self.joined = True
            self.emit("net", "joined", f"{ch} as {self.current}")
            self._status(f"Joined {ch} as {self.current}.")
        elif cmd == "PRIVMSG":
            target, _, text = rest.partition(" :")
            if target.lower() != ch.lower():
                return
            if text.startswith("\x01ACTION ") and text.endswith("\x01"):
                text = "* " + text[8:-1]
            elif text.startswith("\x01"):
                return
            who, msg = unwrap_relay(sender, strip_formatting(text))
            self._chat(who, msg, False)
        elif cmd == "ERROR":
            self._status(rest.lstrip(":"))


# ---------------------------------------------------------------- the window

AUTO = "Automatic"
PAD = 8
LABEL_W = 100   # one label column width for every box, so the fields line up


def dpi_aware() -> None:
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass


def native_theme(root: tk.Tk) -> None:
    style = ttk.Style(root)
    for name in ("vista", "aqua", "clam"):
        if name in style.theme_names():
            style.theme_use(name)
            break
    style.configure("Value.TLabel", foreground="#555555")


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.cfg = load_config()
        self.events: queue.Queue = queue.Queue()
        self.bridge: Bridge | None = None
        self.ports: list[tuple[str, str, bool]] = []

        root.title("SAX-CE Bridge")
        native_theme(root)
        body = ttk.Frame(root, padding=PAD * 1.5)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)

        self._calculator(body).grid(row=0, column=0, sticky="nsew")
        self._connection(body).grid(row=1, column=0, sticky="nsew", pady=(PAD * 1.5, 0))

        buttons = ttk.Frame(body)
        buttons.grid(row=2, column=0, sticky="e", pady=(PAD * 1.5, 0))
        self.run_btn = ttk.Button(buttons, text="Start", command=self.toggle, default="active")
        self.run_btn.pack(side="left")
        ttk.Button(buttons, text="Close", command=self.close).pack(side="left", padx=(PAD, 0))

        self.status = tk.StringVar(value="Ready.")
        bar = ttk.Frame(root, relief="sunken", padding=(PAD, 3))
        bar.pack(fill="x", side="bottom")
        ttk.Label(bar, textvariable=self.status, anchor="w").pack(fill="x")

        root.bind("<Return>", lambda _e: self.toggle() if self.bridge is None else None)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh_ports()
        self.show_network()
        root.update_idletasks()
        root.minsize(root.winfo_reqwidth(), 0)
        root.resizable(True, False)
        root.after(100, self.pump)

        if serial is None:
            self.set_status("pyserial is not installed. Run: pip install pyserial")
            self.run_btn.state(["disabled"])
        elif self.network.get() == "irc":
            self.toggle()  # nothing to type; start right away
        else:
            (self.pw_entry if self.username.get() else self.user_entry).focus_set()

    # ---- layout ----

    def _calculator(self, parent) -> ttk.LabelFrame:
        box = ttk.LabelFrame(parent, text="Calculator", padding=PAD * 1.5)
        box.columnconfigure(1, weight=1)
        box.columnconfigure(0, minsize=LABEL_W)
        ttk.Label(box, text="Port:").grid(row=0, column=0, sticky="w", padx=(0, PAD))
        self.port_var = tk.StringVar()
        self.port_box = ttk.Combobox(box, textvariable=self.port_var, state="readonly", width=34)
        self.port_box.grid(row=0, column=1, sticky="ew")
        ttk.Button(box, text="Refresh", command=self.refresh_ports).grid(row=0, column=2, padx=(PAD, 0))
        ttk.Label(box, text="Status:").grid(row=1, column=0, sticky="w", padx=(0, PAD), pady=(PAD, 0))
        self.calc_state = ttk.Label(box, text="Not connected", style="Value.TLabel")
        self.calc_state.grid(row=1, column=1, sticky="w", pady=(PAD, 0))
        row = ttk.Frame(box)
        row.grid(row=2, column=0, columnspan=3, sticky="e", pady=(PAD, 0))
        self.connect_btn = ttk.Button(row, text="Connect", command=self.connect_serial)
        self.connect_btn.pack(side="left")
        self.disconnect_btn = ttk.Button(row, text="Disconnect", command=self.disconnect_serial)
        self.disconnect_btn.pack(side="left", padx=(PAD, 0))
        self.disconnect_btn.state(["disabled"])
        return box

    def _connection(self, parent) -> ttk.LabelFrame:
        box = ttk.LabelFrame(parent, text="Chat connection", padding=PAD * 1.5)
        box.columnconfigure(1, weight=1)
        box.columnconfigure(0, minsize=LABEL_W)
        self.network = tk.StringVar(value=self.cfg.get("network") or "xmpp")
        ttk.Label(box, text="Connect via:").grid(row=0, column=0, sticky="w", padx=(0, PAD))
        pick = ttk.Frame(box)
        pick.grid(row=0, column=1, columnspan=2, sticky="w")
        self.radios = [ttk.Radiobutton(pick, text=t, value=v, variable=self.network, command=self.show_network)
                       for t, v in (("SAX (Cemetech account)", "xmpp"), ("IRC relay", "irc"))]
        self.radios[0].pack(side="left")
        self.radios[1].pack(side="left", padx=(PAD * 2, 0))
        ttk.Separator(box).grid(row=1, column=0, columnspan=3, sticky="ew", pady=PAD)

        # SAX
        self.sax_box = ttk.Frame(box)
        self.sax_box.columnconfigure(1, weight=1)
        self.sax_box.columnconfigure(0, minsize=LABEL_W)
        self.username = tk.StringVar(value=self.cfg.get("jid", "").partition("@")[0])
        self.password = tk.StringVar()  # memory only
        self.show_pw = tk.BooleanVar(value=False)
        self.room = tk.StringVar(value=self.cfg.get("room", ""))
        self.chat_name = tk.StringVar(value=self.cfg.get("chat_name", ""))
        self.user_entry = self._field(self.sax_box, 0, "Username:", self.username)
        self.pw_entry = self._field(self.sax_box, 1, "Password:", self.password, show="•")
        ttk.Checkbutton(self.sax_box, text="Show", variable=self.show_pw,
                        command=lambda: self.pw_entry.configure(show="" if self.show_pw.get() else "•")
                        ).grid(row=1, column=2, sticky="w", padx=(PAD, 0))
        self.room_entry = self._field(self.sax_box, 2, "Room:", self.room)
        self.name_entry = self._field(self.sax_box, 3, "Name in chat:", self.chat_name)
        ttk.Label(self.sax_box, text="Leave Room and Name empty to use the ones Cemetech assigns.\n"
                                     "The password is not saved.",
                  style="Value.TLabel").grid(row=4, column=1, columnspan=2, sticky="w", pady=(PAD // 2, 0))

        # IRC
        self.irc_box = ttk.Frame(box)
        self.irc_box.columnconfigure(1, weight=1)
        self.irc_box.columnconfigure(0, minsize=LABEL_W)
        self.server = tk.StringVar(value=self.cfg["server"])
        self.irc_port = tk.StringVar(value=str(self.cfg["irc_port"]))
        self.channel = tk.StringVar(value=self.cfg["channel"])
        self.tls = tk.BooleanVar(value=bool(self.cfg["tls"]))
        self.server_entry = self._field(self.irc_box, 0, "Server:", self.server)
        self.port_entry = self._field(self.irc_box, 1, "Port:", self.irc_port, width=8, stretch=False)
        self.tls_check = ttk.Checkbutton(self.irc_box, text="Use TLS", variable=self.tls)
        self.tls_check.grid(row=1, column=2, sticky="w", padx=(PAD, 0))
        self.channel_entry = self._field(self.irc_box, 2, "Channel:", self.channel)
        ttk.Label(self.irc_box, text="SAX is relayed to this channel; you appear under the calculator's nickname.",
                  style="Value.TLabel").grid(row=3, column=1, columnspan=2, sticky="w", pady=(PAD // 2, 0))

        for f in (self.sax_box, self.irc_box):
            f.grid(row=2, column=0, columnspan=3, sticky="nsew")
        ttk.Label(box, text="Status:").grid(row=3, column=0, sticky="w", padx=(0, PAD), pady=(PAD, 0))
        self.net_state = ttk.Label(box, text="Stopped", style="Value.TLabel")
        self.net_state.grid(row=3, column=1, columnspan=2, sticky="w", pady=(PAD, 0))
        self.fields = [self.user_entry, self.pw_entry, self.room_entry, self.name_entry, self.server_entry,
                       self.port_entry, self.channel_entry, self.tls_check, *self.radios]
        return box

    def _field(self, parent, row, label, var, show="", width=30, stretch=True) -> ttk.Entry:
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", padx=(0, PAD), pady=2)
        e = ttk.Entry(parent, textvariable=var, show=show, width=width)
        e.grid(row=row, column=1, sticky="ew" if stretch else "w", pady=2)
        return e

    def show_network(self) -> None:
        sax = self.network.get() == "xmpp"
        self.sax_box.grid() if sax else self.sax_box.grid_remove()
        self.irc_box.grid_remove() if sax else self.irc_box.grid()
        self.root.geometry("")  # fit the height to what's shown

    def set_status(self, text: str) -> None:
        self.status.set(text)

    # ---- calculator ----

    def refresh_ports(self) -> None:
        self.ports = list_ports(self.cfg.get("extra_usb_ids", []))
        values = [AUTO] + [f"{d} – {desc}" + (" (calculator)" if is_calc else "")
                           for d, desc, is_calc in self.ports]
        self.port_box["values"] = values
        want = self.cfg.get("port") or ""
        self.port_var.set(next((v for v in values[1:] if v.split(" – ", 1)[0] == want), AUTO) if want else AUTO)

    def chosen_port(self) -> str:
        v = self.port_var.get()
        return "" if v in ("", AUTO) else v.split(" – ", 1)[0]

    def connect_serial(self) -> None:
        self.cfg["port"] = self.chosen_port()
        save_config(self.cfg)
        if self.bridge is None:
            self.toggle()
            if self.bridge is None:
                return  # it didn't start; leave its reason in the status bar
        else:
            self.bridge.connect_serial(self.cfg["port"])
        self.set_status(f"Looking for the calculator on {self.cfg['port'] or 'any port'}...")

    def disconnect_serial(self) -> None:
        if self.bridge:
            self.bridge.disconnect_serial()

    # ---- bridge ----

    def toggle(self) -> None:
        if self.bridge is not None:
            self.bridge.stop()
            self.bridge = None
            self.run_btn.configure(text="Start")
            for w in self.fields:
                w.state(["!disabled"])
            self.net_state.configure(text="Stopped")
            return
        network = self.network.get()
        if network == "xmpp" and (not self.username.get().strip() or not self.password.get()):
            self.set_status("Enter your Cemetech username and password.")
            (self.pw_entry if self.username.get().strip() else self.user_entry).focus_set()
            return
        try:
            port = int(self.irc_port.get())
        except ValueError:
            self.set_status("The IRC port must be a number.")
            return
        self.cfg.update(network=network, jid=self.username.get().strip().partition("@")[0],
                        room=self.room.get().strip(), chat_name=self.chat_name.get().strip(),
                        server=self.server.get().strip() or "irc.efnet.org", irc_port=port,
                        channel=self.channel.get().strip() or "#cemetech", tls=bool(self.tls.get()),
                        port=self.chosen_port())
        save_config(self.cfg)
        self.bridge = Bridge(self.cfg, lambda *ev: self.events.put(ev),
                                   password=self.password.get() if network == "xmpp" else "")
        self.bridge.start()
        self.run_btn.configure(text="Stop")
        for w in self.fields:
            w.state(["disabled"])

    def close(self) -> None:
        if self.bridge:
            self.bridge.stop()
        self.root.destroy()

    # ---- events from the bridge thread ----

    def pump(self) -> None:
        while True:
            try:
                kind, *args = self.events.get_nowait()
            except queue.Empty:
                break
            if kind in ("status", "log"):
                self.set_status(args[0])
            elif kind == "calc":
                state, detail = args
                self.calc_state.configure(text={"ok": f"Connected as {detail}",
                                                "linked": f"Port {detail} open, waiting for SAXCE"}
                                          .get(state, (detail[:1].upper() + detail[1:] if detail else "Not connected")))
                self.disconnect_btn.state(["!disabled" if state in ("ok", "linked") else "disabled"])
            elif kind == "net":
                state, detail = args
                label = {"joined": "Connected", "connecting": "Connecting", "down": "Disconnected",
                         "off": "Stopped"}.get(state, state.capitalize())
                if state == "down" and self.bridge and self.bridge.xmpp and not self.bridge.xmpp.running:
                    self.toggle()  # gave up (wrong password etc.): unlock the fields
                self.net_state.configure(text=f"{label}: {detail}" if detail else label)
        self.root.after(100, self.pump)


# ---------------------------------------------------------------- terminal

def cli_main() -> None:
    cfg = load_config()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", default=cfg["port"], help="serial port (default: find the calculator)")
    ap.add_argument("--network", choices=("xmpp", "irc"), default=cfg["network"])
    ap.add_argument("--jid", default=cfg["jid"], help="your Cemetech username")
    ap.add_argument("--room", default=cfg["room"], help="SAX room (default: ask the server)")
    ap.add_argument("--server", default=cfg["server"])
    ap.add_argument("--irc-port", type=int, default=cfg["irc_port"])
    ap.add_argument("--tls", action="store_true", default=cfg["tls"])
    ap.add_argument("--channel", default=cfg["channel"])
    a = ap.parse_args()
    if serial is None:
        sys.exit("pyserial is needed: pip install pyserial")
    cfg.update(port=a.port, network=a.network, jid=a.jid, room=a.room,
               server=a.server, irc_port=a.irc_port, tls=a.tls, channel=a.channel)
    save_config(cfg)
    password = ""
    if cfg["network"] == "xmpp":
        import getpass
        password = getpass.getpass(f"Password for {cfg['jid'] or 'your Cemetech account'}: ")

    def show(kind, *args):
        if kind == "chat":
            who, text, _mine = args
            print(f"<{who}> {text}")
        elif kind in ("log", "status"):
            print(args[0])

    bridge = Bridge(cfg, show, password=password)
    bridge.start()
    print("Type a message and press Enter to send it as the calculator's user; Ctrl+C quits.")
    try:
        for line in sys.stdin:
            bridge.say(line)
    except KeyboardInterrupt:
        pass
    bridge.stop()


def install_pyserial() -> bool:
    """Ask, then pip-install pyserial for this Python; True if it can be imported now."""
    global serial
    if not messagebox.askyesno("SAX-CE Bridge", "The bridge needs pyserial to talk to the calculator.\n\n"
                                                "Install it now (pip install --user pyserial)?"):
        return False
    try:
        subprocess.run([sys.executable, "-m", "pip", "install", "--user", "pyserial"], check=True)
        import serial as _serial
        import serial.tools.list_ports  # noqa: F401
        serial = _serial
        return True
    except (OSError, subprocess.CalledProcessError, ImportError) as e:
        messagebox.showerror("SAX-CE Bridge", f"Couldn't install pyserial ({e}).\n\nRun: pip install pyserial")
        return False


def gui_main() -> None:
    dpi_aware()
    root = tk.Tk()
    if serial is None:
        root.withdraw()
        install_pyserial()
        root.deiconify()
    App(root)
    root.mainloop()


def main() -> None:
    # no arguments: the window; --cli (or any option): the terminal version
    if len(sys.argv) == 1 and tk is None:
        print(f"No window: {sys.executable} has no tkinter (on Linux, install python3-tk). "
              "Running in the terminal instead.", file=sys.stderr)
    if len(sys.argv) > 1 or tk is None:
        if "--cli" in sys.argv:
            sys.argv.remove("--cli")
        cli_main()
    else:
        gui_main()


if __name__ == "__main__":
    main()
