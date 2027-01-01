# SAX-CE

A Cemetech SAX chat client for the TI-84 Plus CE.

**PC bridge:** `saxce-bridge`, a compiled program with a window (Rust, in `bridge/`).

The original calculator SAX program ran over CALCnet/globalCALCnet, which
needs the I/O link port. The CE doesn't have one, so this version talks over
USB instead:

```
TI-84 Plus CE  --USB serial-->  saxce-bridge  --XMPP (wss://xmpp.cemetech.net/ws)-->  SAX
   SAXCE.8xp                     (the bridge window)
```

The bridge signs in to SAX itself, on Cemetech's chat server, with your
Cemetech username and password, the way the site's own chat does: it signs
in to cemetech.net, gets the chat sign-in the site hands out
(`/_sax/connection_params`), and joins the SAX room. If that sign-in doesn't work for your account, switch
the window to **IRC relay**: SAX is also relayed to `#cemetech` on EFnet by
Cemetech's bot (saxjax), and the bridge can join that channel under the
calculator's nickname instead.

| Where | What |
| --- | --- |
| [Latest release](https://github.com/XSamuraiCoder/SAX-CE/releases/tag/latest) | `SAXCE.zip`: the calculator program, `README.txt` and the bridge for Windows and Linux, built from `main` |
| `README.txt` | user instructions packed into `SAXCE.zip` |
| `c/` | the CE calculator program (C) |
| `bridge/` | the PC bridge (Rust) |
| `python/`, `start-bridge.cmd` / `.sh` | the earlier Python bridge, kept as a fallback |
| `src/`, `tools/`, `pyproject.toml` | the earlier CE program (TIpy-asm), no longer released |
| `plus/` | the TI-84 Plus / Plus SE version (`SAXPLUS.zip` in the release) |

## Calculator program

Written in C for the [CE C/C++ Toolchain](https://github.com/CE-Programming/toolchain)
(`c/src/main.c`).

Send `SAXCE.8xp` to the calculator, along with the CE C libraries
([clibs.8xg](https://github.com/CE-Programming/libraries/releases)) if it
doesn't have them. Run it from Cesium, or with `Asm(prgmSAXCE)`.

| Key | Action |
| --- | --- |
| letters / numbers | type (green letter labels) |
| `alpha` | cycle letter mode: abc → ABC → 123 |
| `2nd` | show / hide the on-screen keyboard |
| arrows + `enter` | (keyboard shown) pick and press a key; Shift, Sym, Space, Del, Send |
| `del` | backspace |
| `enter` | send (keyboard hidden) |
| `graph` | send, whether the keyboard is shown or not |
| `↑` / `↓` | scroll history (keyboard hidden) |
| `y=` | next chat font |
| `mode` | change nickname |
| `clear` | clear the input line, or quit if it's empty |

**Nickname:** up to 8 characters: letters, digits and `- _ [ ] { } | ^ \``,
not starting with a digit or `-`. It's the name your own lines show under on
the calculator. On SAX you appear under your Cemetech username, since that's
the account the bridge signs in with (over IRC, under this nickname). A longer name saved by an older
version is kept, cut to its first 8 valid characters (press `mode` to change
it).

**Fonts:** text starts in the 8 px system font. `y=` steps through
every font in every [fontlibc](https://ce-programming.github.io/toolchain/libraries/fontlibc.html)
font pack on the calculator (6 to 24 px tall), then back to the built-in
one, showing each one's name and size ("Font: DrSans 10px"). The choice is
saved.

The chat keeps the last 24 messages. Settings (nickname, keyboard on/off,
font) are stored in the AppVar `SAXCFG`.

Build with the toolchain's `bin/` on your `PATH`:

```bash
make -C c       # writes c/bin/SAXCE.8xp
```

On every push to `main`, GitHub Actions tests and builds the bridge on
Windows and Linux, builds both calculator programs, and publishes
`SAXCE.zip` and `SAXPLUS.zip` as the
[Latest release](https://github.com/XSamuraiCoder/SAX-CE/releases/tag/latest).

## TI-84 Plus version (`plus/`)

`SAXPLUS.8xp` is the same chat client for the TI-84 Plus and Plus SE. It
plugs in with the calculator's own mini-USB cable and uses the same bridge,
protocol and `SAXCFG` settings. Built with TIpy-asm's classic target and
its USB serial driver. It's about 12.7 KB, over the 8,811 bytes TI-OS runs
with `Asm(`, so run it from Doors CS (the TI-83 Plus has no USB, so it isn't
supported).

![SAXPLUS on a 96x64 screen](plus/screen.png)

The 96x64 screen shows 24 columns by 8 lines in a 3x5 font (defined in
`plus/tools/make_tables.py`); the last 8 messages are kept. Keys are the
CE's, minus the on-screen keyboard and fonts. Build with `tipy-asm build`
in `plus/` (needs SPASM-ng). User instructions are in `plus/README.txt`.

## PC bridge (`bridge/`)

A single compiled program. Run it with no arguments for the window, or with
`--cli --jid yourname` in a terminal (`--network irc` for IRC; `--help` for
the rest).

```bash
cargo build --release --manifest-path bridge/Cargo.toml   # Linux needs libudev-dev
cargo test --release --manifest-path bridge/Cargo.toml    # fake calculator and chat servers
```

- **Serial connection:** pick the calculator's port, or leave it on
  **Auto** to find it by its USB ID (`16c0:05e1` or `0451:e008`). Connect,
  disconnect, and refresh the port list from the window.
- **SAX (Cemetech account)**, the default: your Cemetech username and
  password (with Show; kept in memory only, never saved), room (blank: ask
  the server and pick the SAX room) and the name to use in the room (blank:
  your username). It signs in to cemetech.net, fetches `/_sax/connection_params` (the
  chat account, a server-issued password, the room and the WebSocket
  address), and signs in to the chat with those over `wss://`. It adds a digit to
  the name if it's taken in the room, answers server pings and pings back
  every minute, holds messages until it's joined, and reconnects with a
  growing delay. A wrong password stops it (no retry loop) and unlocks the
  fields.
- **IRC relay:** server, port, channel and TLS (default `irc.efnet.org:6667`,
  `#cemetech`). It signs on early as the last nickname used and adds a digit
  if the nick is taken.
- **Status bar:** the latest thing the bridge did or ran into. The chat
  itself is on the calculator.

The earlier Python version of the bridge is `python/saxce.py` (details in
[python/README.md](python/README.md)).

**Linux note:** to open the calculator's port without root, your user needs
to be in the `dialout` group (`sudo usermod -aG dialout $USER`, then log out
and back in).

## Wire protocol

ASCII, one `\n`-terminated line per message, over USB CDC serial:

| Direction | Line | Meaning |
| --- | --- | --- |
| calc → PC | `H <nick>` | hello / nick change |
| calc → PC | `M <text>` | send a chat message |
| PC → calc | `M <nick>\t<text>` | incoming chat message |
| PC → calc | `S <text>` | status notice |
| PC → calc | `R` | request a hello (sent every 0.5 s until one arrives) |
