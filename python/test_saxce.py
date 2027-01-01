"""The bridge end to end, against a fake calculator and fake IRC and XMPP servers.

    python -m unittest test_saxce.py
"""

import base64
import hashlib
import re
import socket
import threading
import time
import unittest

import saxce


class FakeCalc:
    """A serial port that plays SAXCE: answers "R" with a hello, then says something."""

    def __init__(self):
        self.to_bridge = b""
        self.written: list[str] = []
        self.lock = threading.Lock()

    def read(self, n):
        with self.lock:
            data, self.to_bridge = self.to_bridge[:n], self.to_bridge[n:]
        return data

    def write(self, data):
        for line in data.decode().splitlines():
            self.written.append(line)
            if line == "R":
                self.send("H akhil\nM queued before joining\n")
        return len(data)

    def send(self, text):
        with self.lock:
            self.to_bridge += text.encode()

    def close(self):
        pass


class FakeIrc(threading.Thread):
    """Makes "akhil" take a digit, welcomes, joins, pings, and relays a SAX line."""

    def __init__(self):
        super().__init__(daemon=True)
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen()
        self.port = self.srv.getsockname()[1]
        self.got: list[str] = []

    def run(self):
        conn, _ = self.srv.accept()
        buf, nick, user = b"", "", False
        while True:
            data = conn.recv(4096)
            if not data:
                return
            buf += data
            while b"\r\n" in buf:
                raw, buf = buf.split(b"\r\n", 1)
                line = raw.decode()
                self.got.append(line)
                cmd, _, arg = line.partition(" ")
                if cmd == "NICK" and arg == "akhil":
                    conn.sendall(b":srv 433 * akhil :Nickname is already in use\r\n")
                    continue
                if cmd == "NICK":
                    nick = arg
                if cmd == "USER":
                    user = True
                if cmd in ("NICK", "USER") and user and nick:
                    conn.sendall(f":srv 001 {nick} :Welcome\r\n".encode())
                if cmd == "JOIN":
                    conn.sendall(f":{nick}!u@h JOIN {arg}\r\nPING :keepalive\r\n".encode())
                    conn.sendall(f":saxjax!s@h PRIVMSG {arg} :(SAX) [Kerm] \x02hello\x02 calc\r\n".encode())


class FakeXmpp(threading.Thread):
    """An XMPP-over-WebSocket server: takes one PLAIN sign-in, lists a SAX room,
    makes the first nick conflict, then relays."""

    def __init__(self):
        super().__init__(daemon=True)
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        self.got = []

    def send(self, text):
        data = text.encode()
        n = len(data)
        head = bytes([0x81, n]) if n < 126 else bytes([0x81, 126]) + n.to_bytes(2, "big")
        self.conn.sendall(head + data)

    def exact(self, n):
        out = b""
        while len(out) < n:
            data = self.conn.recv(n - len(out))
            if not data:
                raise EOFError
            out += data
        return out

    def frames(self):
        try:
            while True:
                b0, b1 = self.exact(2)
                n = b1 & 0x7F
                if n == 126:
                    n = int.from_bytes(self.exact(2), "big")
                mask = self.exact(4)
                payload = bytes(b ^ mask[i & 3] for i, b in enumerate(self.exact(n)))
                if b0 & 0x0F == 8:
                    return
                yield payload.decode()
        except (EOFError, OSError):
            return

    def run(self):
        self.conn, _ = self.srv.accept()
        head = b""
        while b"\r\n\r\n" not in head:
            head += self.conn.recv(4096)
        key = re.search(rb"Sec-WebSocket-Key: (\S+)", head).group(1)
        accept = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest()).decode()
        self.conn.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           f"Sec-WebSocket-Accept: {accept}\r\nSec-WebSocket-Protocol: xmpp\r\n\r\n").encode())
        opens = 0
        room = "sax-ng@conference.xmpp.example"
        for st in self.frames():
            self.got.append(st)
            iq = re.search(r'id="([^"]+)"', st)
            if st.startswith("<open"):
                opens += 1
                self.send('<open xmlns="urn:ietf:params:xml:ns:xmpp-framing" from="xmpp.example" id="s" version="1.0"/>')
                if opens == 1:
                    self.send('<features xmlns="http://etherx.jabber.org/streams"><mechanisms '
                              'xmlns="urn:ietf:params:xml:ns:xmpp-sasl"><mechanism>PLAIN</mechanism></mechanisms></features>')
                else:
                    self.send('<features xmlns="http://etherx.jabber.org/streams">'
                              '<bind xmlns="urn:ietf:params:xml:ns:xmpp-bind"/></features>')
            elif st.startswith("<auth"):
                token = re.search(r">([^<]+)<", st).group(1)
                ok = base64.b64decode(token) == b"\0akhil\0hunter2"
                self.send('<success xmlns="urn:ietf:params:xml:ns:xmpp-sasl"/>' if ok else
                          '<failure xmlns="urn:ietf:params:xml:ns:xmpp-sasl"><not-authorized/></failure>')
            elif "xmpp-bind" in st:
                self.send(f'<iq type="result" id="{iq.group(1)}"><bind xmlns="urn:ietf:params:xml:ns:xmpp-bind">'
                          '<jid>akhil@xmpp.example/r</jid></bind></iq>')
            elif "disco#items" in st and 'to="xmpp.example"' in st:
                self.send(f'<iq type="result" id="{iq.group(1)}" from="xmpp.example"><query xmlns="http://jabber.org/protocol/disco#items">'
                          '<item jid="pubsub.xmpp.example"/><item jid="conference.xmpp.example"/></query></iq>')
            elif "disco#items" in st:
                self.send(f'<iq type="result" id="{iq.group(1)}"><query xmlns="http://jabber.org/protocol/disco#items">'
                          f'<item jid="lobby@conference.xmpp.example"/><item jid="{room}"/></query></iq>')
            elif 'type="unavailable"' in st:
                pass  # leaving
            elif st.startswith("<presence") and f'to="{room}/Akhil"' in st:
                self.send(f'<presence from="{room}/Akhil" type="error"><error type="cancel"><conflict '
                          'xmlns="urn:ietf:params:xml:ns:xmpp-stanzas"/></error></presence>')
            elif st.startswith("<presence") and f'to="{room}/Akhil1"' in st:
                self.send(f'<presence from="{room}/Akhil1"><x xmlns="http://jabber.org/protocol/muc#user">'
                          '<status code="110"/></x></presence>')
                self.send(f'<message from="{room}/Kerm" type="groupchat"><body>hello &amp; welcome</body></message>')
                self.send('<iq type="get" id="p1" from="xmpp.example"><ping xmlns="urn:xmpp:ping"/></iq>')
            elif st.startswith("<message"):
                mid = re.search(r'id="([^"]+)"', st).group(1)
                body = re.search(r"<body>(.*)</body>", st).group(1)
                self.send(f'<message from="{room}/Akhil1" type="groupchat" id="{mid}"><body>{body}</body></message>')


def wait_for(fn, what, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


class BridgeTest(unittest.TestCase):
    def test_calculator_to_irc_and_back(self):
        irc = FakeIrc()
        irc.start()
        calc = FakeCalc()
        events = []
        cfg = dict(saxce.DEFAULTS, network="irc", server="127.0.0.1", irc_port=irc.port, port="FAKE")
        saxce.save_config = lambda cfg: None  # keep the real settings file out of it
        bridge = saxce.Bridge(cfg, lambda *ev: events.append(ev), open_serial=lambda device: calc)
        bridge.start()
        try:
            wait_for(lambda: ("net", "joined", "#cemetech as akhil1") in events, "join")
            self.assertIn("R", calc.written)                     # asked for a hello
            self.assertIn("NICK akhil1", irc.got)                # a taken nick gets a digit
            wait_for(lambda: "PONG :keepalive" in irc.got, "pong")
            # the relayed SAX line reaches the calculator under the speaker's name
            wait_for(lambda: "M Kerm\thello calc" in calc.written, "relayed line")
            wait_for(lambda: "PRIVMSG #cemetech :queued before joining" in irc.got, "queued message")
            bridge.say("from the pc\r\nQUIT :sneaky")
            wait_for(lambda: any(l.startswith("PRIVMSG #cemetech :from the pc") for l in irc.got), "pc message")
            self.assertNotIn("QUIT :sneaky", irc.got)          # one message, one IRC line
            self.assertIn("M akhil\tfrom the pc QUIT :sneaky", calc.written)
        finally:
            bridge.stop()

    def test_calculator_to_sax_over_xmpp(self):
        xmpp = FakeXmpp()
        xmpp.start()
        calc = FakeCalc()
        events = []
        cfg = dict(saxce.DEFAULTS, network="xmpp", jid="Akhil", port="FAKE")
        saxce.save_config = lambda cfg: None
        asked = []

        def fetch_params(user, password):  # what the website's /_sax/connection_params hands out
            asked.append((user, password))
            return {"jid": "akhil@xmpp.example", "password": "hunter2", "nickname": "Akhil",
                    "ws": f"ws://127.0.0.1:{xmpp.port}/ws", "bridgeJids": []}

        bridge = saxce.Bridge(cfg, lambda *ev: events.append(ev), open_serial=lambda device: calc,
                              password="forum-password", fetch_params=fetch_params)
        bridge.start()
        try:
            wait_for(lambda: ("net", "joined", "SAX as Akhil1") in events, "join")   # found the room, nick retried
            wait_for(lambda: "M Kerm\thello & welcome" in calc.written, "room message on the calculator")
            wait_for(lambda: any(g.startswith('<iq type="result" id="p1"') for g in xmpp.got), "ping answer")
            wait_for(lambda: any("queued before joining" in g for g in xmpp.got), "queued calc message")
            bridge.say("a <b> & c")
            wait_for(lambda: any("<body>a &lt;b&gt; &amp; c</body>" in g for g in xmpp.got), "pc message")
            time.sleep(0.3)
            mine = [e for e in events if e[0] == "chat" and e[3]]
            self.assertEqual([e[2] for e in mine], ["queued before joining", "a <b> & c"])  # echoes not doubled
            self.assertEqual(asked, [("Akhil", "forum-password")])  # the forum sign-in got the typed account
            self.assertNotIn("forum-password", repr(cfg))
        finally:
            bridge.stop()
        wait_for(lambda: any(g.startswith("<close") for g in xmpp.got), "stream close")

    def test_helpers(self):
        self.assertEqual(saxce.calc_nick("xsamuraicalc"), "xsamurai")
        self.assertEqual(saxce.irc_nick("xsamuraicalc", 2), "xsamurai2")
        self.assertEqual(saxce.unwrap_relay("saxjax", "(SAX) <Kerm> hi"), ("Kerm", "hi"))
        self.assertEqual(saxce.strip_formatting("\x0304,01red\x03 \x02bold\x02"), "red bold")
        self.assertEqual(saxce.ascii_clean("héllo\tx", 10), "h?llo x")


if __name__ == "__main__":
    unittest.main()
