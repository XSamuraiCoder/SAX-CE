===========================================================================
 SAXPLUS v1.1 - SAX chat for the TI-84 Plus
===========================================================================
 Author:    Akhilesh Gollapudi (XSamuraiCoder)
 Version:   1.1 (December 2026)
 Platform:  TI-84 Plus / TI-84 Plus Silver Edition, plus a PC (Windows or
            Linux)
 Source:    https://github.com/XSamuraiCoder/SAX-CE
 Contact:   https://github.com/XSamuraiCoder/SAX-CE/issues
===========================================================================


DESCRIPTION
-----------
SAXPLUS lets you read and post in SAX, Cemetech's chat, from a TI-84 Plus.
It plugs into a computer with the calculator's own mini-USB cable. A small
program on the computer (the bridge, included in the bridge folder) signs
in to SAX with your Cemetech account and passes messages to and from the
calculator. It's the same bridge the CE version (SAXCE) uses.


REQUIREMENTS
------------
Calculator:
- TI-84 Plus or TI-84 Plus Silver Edition (the TI-83 Plus has no USB)
- Doors CS 7 (https://dcs.cemetech.net), to run the program. SAXPLUS is
  bigger than the 8,811 bytes TI-OS runs from the home screen.
Computer:
- Windows or 64-bit Linux
- The calculator's mini-USB cable
- A Cemetech account


FILES
-----
SAXPLUS.8xp               the program
README.txt                this file
bridge/saxce-bridge.exe   the PC bridge for Windows
bridge/saxce-bridge       the PC bridge for Linux
bridge/saxce.py           the same bridge in Python, as a fallback


INSTALLATION
------------
1. Install Doors CS 7 if you don't have it, then send SAXPLUS.8xp to the
   calculator with TI Connect or TILP.
2. Close TI Connect afterwards. It can hold on to the USB connection.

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
1. Open Doors CS and run SAXPLUS from it. (Asm(prgmSAXPLUS) on the home
   screen doesn't work: the program is too big for TI-OS to run itself.)
2. The first time, it asks for a nickname: up to 8 characters, letters,
   digits and - _ [ ] { } | ^ `, not starting with a digit or -. Your own
   lines show under it on the calculator. On SAX people see your Cemetech
   username (over the IRC relay, this nickname).
3. Plug the calculator into the computer. The computer may make a
   disconnect sound as the calculator switches to a serial port; that's
   normal. The bridge finds it, and the top line changes to "online".
4. Type a message and press [enter] to send it.


KEYS
----
letter keys   type (the green letters above the keys)
[alpha]       switch abc / ABC / 123 (shown at the bottom right)
[enter]       send
[graph]       send
[del]         backspace
up / down     scroll the chat
[mode]        change nickname
[clear]       clear the line, or quit if it's already empty


SCREEN
------
Chat is drawn in a small 3x5 font: 24 characters by 8 lines. The last 8
messages are kept, up to 120 characters each.


SETTINGS
--------
Your nickname is saved in the AppVar SAXCFG (the same one the CE version
uses). Delete it to start fresh.


TROUBLESHOOTING
---------------
"offline" in the top line
    The USB link isn't up. Make sure the bridge window is open, unplug and
    replug the cable, and close TI Connect.

"ERR:INVALID" or "ERR:MEMORY" when running it
    TI-OS can't run programs this big from the home screen. Run SAXPLUS
    from Doors CS instead.

"No USB on this calc"
    This is a TI-83 Plus, which has no USB port.

"Not connected" when sending
    Same as "offline". Your message is kept, so send it again once you're
    online.

"Sign-in failed: wrong username or password"
    Check your Cemetech username and retype the password (tick Show to
    check it). If it still fails, use "IRC relay".

The bridge window can't find the calculator
    Make sure SAXPLUS is running, press Refresh, and pick its port.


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
Built with TIpy-asm: https://github.com/XSamuraiCoder/TIpy-asm
SAX and the original CALCnet SAX client: Cemetech (https://www.cemetech.net)


VERSION HISTORY
---------------
1.1   The bridge is a compiled program; the computer no longer needs
      Python.
1.0   First release.
