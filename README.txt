===========================================================================
 SAXCE v2.0 - SAX chat for the TI-84 Plus CE
===========================================================================
 Author:    Akhilesh Gollapudi (XSamuraiCoder)
 Version:   2.0 (December 2026)
 Platform:  TI-84 Plus CE / TI-83 Premium CE, plus a PC (Windows or Linux)
 Source:    https://github.com/XSamuraiCoder/SAX-CE
 Contact:   https://github.com/XSamuraiCoder/SAX-CE/issues
===========================================================================


DESCRIPTION
-----------
SAXCE lets you read and post in SAX, Cemetech's chat, from your calculator.
The original SAX program used CALCnet over the link port, which the CE
doesn't have, so SAXCE talks over the USB cable instead. A small program on
the computer (the bridge, included in the bridge folder) signs in to SAX
with your Cemetech account and passes messages to and from the calculator.

Features:
- Chat history with scrolling (the last 24 messages), word wrap and a
  color for each name
- Typing with the letter keys, or an on-screen keyboard
- Any fontlibc font on the calculator, picked with [y=]
- Messages typed while offline are kept until you're back online


REQUIREMENTS
------------
Calculator:
- TI-84 Plus CE or TI-83 Premium CE
- The CE C libraries (clibs.8xg), from
  https://github.com/CE-Programming/libraries/releases
- On OS 5.5 and newer, arTIfiCE (or similar) to run assembly programs
Computer:
- Windows or 64-bit Linux
- The calculator's USB cable
- A Cemetech account


FILES
-----
SAXCE.8xp                 the program
README.txt                this file
bridge/saxce-bridge.exe   the PC bridge for Windows
bridge/saxce-bridge       the PC bridge for Linux
bridge/saxce.py           the same bridge in Python, as a fallback


INSTALLATION
------------
1. Send clibs.8xg (if you don't have the libraries) and SAXCE.8xp to the
   calculator with TI Connect CE, TILP or WebTILP.
2. Close TI Connect CE afterwards. It can hold on to the USB connection.


SETTING UP THE BRIDGE
---------------------
1. Unzip, then run the program in the bridge folder: saxce-bridge.exe on
   Windows (if SmartScreen stops it, choose More info, Run anyway), or
   ./saxce-bridge on Linux (if needed: chmod +x saxce-bridge).
2. Under "Chat connection", type your Cemetech username and password and
   press Start. The password isn't saved; you type it each time.
3. Leave the port on Automatic (or pick the calculator's port).
4. Leave the window open while you chat.

If signing in doesn't work for your account, pick "IRC relay" and press
Start. SAX is also relayed to the #cemetech IRC channel, and the bridge
joins it under your calculator's nickname.

Linux: to use the USB port without root, add yourself to the dialout group
("sudo usermod -aG dialout $USER"), then log out and back in.

If the program doesn't run on your computer, "python bridge/saxce.py" does
the same job (needs Python 3.10+ and pyserial).


USAGE
-----
1. Run SAXCE from Cesium, or with Asm(prgmSAXCE) on the home screen.
2. The first time, it asks for a nickname: up to 8 characters, letters,
   digits and - _ [ ] { } | ^ `, not starting with a digit or -. Your own
   lines show under it on the calculator. On SAX people see your Cemetech
   username (over the IRC relay, this nickname).
3. Plug the calculator into the computer. The bridge finds it, and the top
   bar on the calculator changes to "online".
4. Type a message and press [enter] or [graph] to send it.


KEYS
----
letter keys   type (the green letters above the keys)
[alpha]       switch abc / ABC / 123
[2nd]         show or hide the on-screen keyboard
arrows        move around the on-screen keyboard (when shown)
[enter]       send, or press the selected key when the keyboard is shown
[graph]       send (always)
[del]         backspace
up / down     scroll the chat (keyboard hidden)
[y=]          next font
[mode]        change nickname
[clear]       clear the line, or quit if it's already empty


FONTS
-----
SAXCE starts in the plain 8 pixel system font. [y=] steps
through every font in every fontlibc font pack on the calculator, then
back to the built-in one, and shows each one's name ("Font: DrSans 10px").
Fonts smaller than 6 or taller than 24 pixels are skipped. Your choice is
saved.


SETTINGS
--------
Your nickname, keyboard on/off and font are saved in the AppVar SAXCFG.
Delete it to start fresh.


TROUBLESHOOTING
---------------
"offline" in the top bar
    The USB link isn't up. Make sure SAXCE is running and the bridge
    window is open, unplug and replug the cable, and close TI Connect CE.

"Not connected" when sending
    Same as above. Your message is kept, so send it again once you're
    online.

"Sign-in failed: wrong username or password"
    Check your Cemetech username and retype the password (tick Show to
    check it). If it still fails, use "IRC relay".

The bridge window can't find the calculator
    Make sure SAXCE is running, press Refresh, and pick its port.

The program won't start, or asks for a library
    Install clibs.8xg (see Requirements).
    On OS 5.5 and newer, assembly programs need arTIfiCE (or similar).

The computer makes a disconnect sound when SAXCE starts
    That's normal: the calculator briefly drops its usual USB connection
    and comes back as a serial port.


HOW IT WORKS
------------
SAX runs on Cemetech's XMPP chat server. The bridge signs in to
cemetech.net with your account, gets the chat sign-in the site hands out
(the same way the SAX box on the website does), joins the SAX room over an
encrypted connection, and passes messages between it and the calculator
over USB serial. Over the IRC relay, it joins #cemetech on EFnet instead,
which Cemetech's bot relays to SAX.


CREDITS
-------
Program and bridge: Akhilesh Gollapudi (XSamuraiCoder)
Built with the CE C/C++ Toolchain: https://github.com/CE-Programming/toolchain
SAX and the original CALCnet SAX client: Cemetech (https://www.cemetech.net)


VERSION HISTORY
---------------
2.0   New look. The program is rewritten in C and the bridge in Rust, so
      the computer no longer needs Python.
1.1   The bridge is a single Python file with a window, included in the
      zip. It signs in to SAX with your Cemetech account, or goes through
      the IRC relay.
1.0   First release.
