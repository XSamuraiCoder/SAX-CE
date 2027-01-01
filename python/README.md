# SAX-CE Bridge (Python)

Connects the calculator to Cemetech's SAX chat. By default it signs in to
SAX on Cemetech's chat server with your Cemetech account and joins the SAX
room. It can also go through the `#cemetech` IRC channel on EFnet, which
Cemetech's bot (saxjax) relays to SAX:

```
calculator --USB serial--> saxce.py --XMPP (wss://xmpp.cemetech.net/ws)--> SAX
calculator --USB serial--> saxce.py --IRC--> #cemetech (EFnet) <--saxjax--> SAX
```

```bash
python saxce.py                              # the window
python saxce.py --cli --jid yourname         # in a terminal (asks for the password)
python saxce.py --cli --network irc          # over IRC instead
python -m unittest test_saxce.py
```

Needs Python 3.10+ and pyserial; the rest is the standard library. The
window uses Tkinter, which ships with Python on Windows (on Linux, install
`python3-tk`). `start-bridge.cmd` / `start-bridge.sh` in the project folder
install pyserial if needed and open the window.

| File | What |
| --- | --- |
| `saxce.py` | the whole bridge in one file: the window, the calculator serial link, SAX over XMPP (WebSocket, RFC 6455 / 7395), IRC, and the terminal version |
| `test_saxce.py` | end-to-end tests with a fake calculator and fake XMPP and IRC servers |

**The window** has two boxes and a status bar. The chat itself is on the
calculator.
- **Calculator:** the serial port (**Automatic** finds the calculator by its
  USB ID, 16C0:05E1 or 0451:E008), **Refresh**, **Connect** and
  **Disconnect**, and whether SAXCE has said hello.
- **Chat connection:** **SAX (Cemetech account)** with your Cemetech
  username and password (**Show** to check it; never saved), and optionally
  a room and a name in chat (empty: the ones Cemetech assigns); or
  **IRC relay** with server, port, TLS and channel (defaults:
  `irc.efnet.org`, 6667, `#cemetech`), which starts by itself when the
  window opens. **Start** / **Stop** (or Enter) runs the bridge.
- **Status bar:** the latest thing the bridge did or ran into.

**SAX over XMPP:**
- Connects to the WebSocket with the `xmpp` subprotocol and signs in with
  SASL PLAIN. The password only goes over `wss://` (encrypted); a `ws://`
  address is refused unless it's this computer (for the tests).
- Binds a resource, sends presence, then asks the server for its services
  (disco#items), takes the conference service and its rooms, and joins
  `sax-ng` (or any room with "sax" in its name, or the only room). If it
  finds none, it uses `sax-ng@conference.cemetech.net`, the room the site widget joins.
- If the name is taken in the room it tries name1, name2, ...
- Shows the last 30 messages of history (as the site widget does), answers server pings, pings the
  server every minute, and treats 150 s of silence as a dropped link.
- Holds up to 20 messages until it's joined, then sends about one a second.
- A wrong password, a missing room or a ban stops it with a message instead
  of retrying; a dropped connection is retried after 5 s, doubling to 60 s.
- Leaves the room and closes the stream properly when stopped.

**IRC relay:**
- Signs on as the calculator's nickname, adding a digit if it's taken
  (EFnet allows 9 characters). It signs on early as the last nickname used,
  so it's usually in the channel by the time the calculator connects.
- Answers server PINGs, holds messages until it's joined, and reconnects
  with a growing delay.
- Shows SAX users relayed by the bot under their own names, and removes IRC
  colour codes. Never sends two IRC lines for one message.

**Calculator side:** asks the calculator to say hello until it does, and
reconnects when it's plugged back in.

Settings (network, account name, room, chat name, servers, serial port,
last nickname) are saved in `%APPDATA%\SAX-CE\bridge.json` (Windows) or
`~/.config/SAX-CE/bridge.json`. The password never is.

**Linux note:** to open the calculator's port without root, your user needs
to be in the `dialout` group (`sudo usermod -aG dialout $USER`, then log out
and back in).
