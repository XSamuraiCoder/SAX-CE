# SAXCE for the TI-84 Plus - SAX chat over the calculator's USB port
# Akhilesh Gollapudi
#
# Build with tipy-asm (classic target). Same bridge, protocol and SAXCFG
# settings as the CE version, on a 96x64 screen: a 3x5 font, 24 columns,
# 8 rows of chat. Fixed text and the font live in tables.py.

from ti84 import file, graphics, keyboard, serial

from tables import (GLYPHS, KEPT, KEY_LOWER, KEY_NUMBER, LINKED, MODE_ABC, MORE, MSG_LEN, MSG_START,
                    MSG_TEXT, NICK_EMPTY, NICK_HELP1, NICK_HELP2, NICK_HELP3, NICK_LABEL,
                    NICK_TITLE, NO_LINK, NO_USB, ONLINE, PLUG_IN, PROMPT, SHORTENED, TITLE, TYPE_FIRST,
                    UNLINKED, WELCOME)

# Layout (pixels)
CW = 4                  # character cell: 3x5 glyph plus a 1px gap
LH = 6                  # line height
COLS = 24               # 96 / 4
LOG_Y = 8               # first chat row
LOG_ROWS = 8            # rows 8..55
INPUT_Y = 58

# Limits (a classic program has to stay small)
NICK_MAX = 8
TEXT_MAX = 120
LOG_MAX = 8
RX_MAX = 15 + 200 + 8
CFG_MAX = 40

ED_NONE = 0
ED_CHANGED = 1
ED_SUBMIT = 2

# each log entry is one line of text: "nick: message", or just a status
nick = [0] * (NICK_MAX + 1)
text_in = [0] * (200 + 1)
log_text = [0] * (LOG_MAX * TEXT_MAX)
log_text_len = [0] * LOG_MAX
rx = [0] * (RX_MAX + 1)
cfg = [0] * CFG_MAX

nick_len = 0
text_len = 0
mode = 0                # alpha keys: 0 abc, 1 ABC, 2 123
log_head = 0
log_count = 0
scroll = 0
rx_len = 0
linked = 0
hello_sent = 0
has_usb = 1
nick_changed = 0
dirty = 1               # repaint the chat screen
dirty_input = 0         # repaint only the input row


# text: each character is a 3x5 glyph in a 4x6 cell

def draw_code(code, x, y):
    if code < 33 or code > 126:
        return
    bits = GLYPHS[code - 32]
    mask = 16384
    for row in range(5):
        for col in range(3):
            if bits & mask:
                graphics.pixel(x + col, y + row)
            mask = mask >> 1


def draw_msg(msg, x, y):
    for i in range(MSG_LEN[msg]):
        draw_code(MSG_TEXT[MSG_START[msg] + i], x, y)
        x += CW
    return x


def clear_row(y):
    # 96x6 strip of white
    graphics.fill_rect(0, y, 96, LH, 0)


# chat log

def clean(code):
    return code if 32 <= code <= 126 else 63


def log_start():
    global log_head, log_count, scroll, dirty
    slot = log_head
    log_text_len[slot] = 0
    log_head = (log_head + 1) % LOG_MAX
    if log_count < LOG_MAX:
        log_count += 1
    scroll = 0
    dirty = 1
    return slot


def log_add(slot, code):
    n = log_text_len[slot]
    if n < TEXT_MAX:
        log_text[slot * TEXT_MAX + n] = clean(code)
        log_text_len[slot] = n + 1


def log_status(msg):
    slot = log_start()
    for i in range(MSG_LEN[msg]):
        log_add(slot, MSG_TEXT[MSG_START[msg] + i])


def entry_rows(slot):
    n = log_text_len[slot]
    return 1 if n == 0 else (n + COLS - 1) // COLS


def draw_entry(slot, top):
    # fixed-width wrap: COLS characters per row; rows outside the log are skipped
    base = slot * TEXT_MAX
    for i in range(log_text_len[slot]):
        r = top + i // COLS
        if 0 <= r < LOG_ROWS:
            draw_code(log_text[base + i], (i % COLS) * CW, LOG_Y + r * LH)


def newest(k):
    return (log_head + LOG_MAX - 1 - k) % LOG_MAX


def total_rows():
    rows = 0
    for k in range(log_count):
        rows += entry_rows(newest(k))
    return rows


# nick rules

def nick_char_ok(code, first):
    # A-Z [ \ ] ^ _ ` a-z { | } are 65..125; digits and - can't come first
    if 65 <= code <= 125:
        return 1
    if first:
        return 0
    return 1 if 48 <= code <= 57 or code == 45 else 0


# screens

def draw_header():
    graphics.fill_rect(0, 0, 96, 7, 0)
    x = draw_msg(TITLE, 0, 0) + CW
    for i in range(nick_len):
        draw_code(nick[i], x, 0)
        x += CW
    if linked:
        draw_msg(ONLINE, 96 - 6 * CW, 0)
    else:
        draw_msg(NO_LINK, 96 - 7 * CW, 0)
    graphics.fill_rect(0, 6, 96, 1, 1)


def draw_input(label):
    # label, the end of the line, a cursor, and the letter mode at the right
    clear_row(INPUT_Y)
    x = draw_msg(label, 0, INPUT_Y) + CW
    room = (96 - x) // CW - 2
    first = text_len - room if text_len > room else 0
    for i in range(first, text_len):
        draw_code(text_in[i], x, INPUT_Y)
        x += CW
    graphics.fill_rect(x, INPUT_Y + 5, 3, 1, 1)
    draw_code(MSG_TEXT[MSG_START[MODE_ABC + mode]], 92, INPUT_Y)


def draw_log():
    graphics.fill_rect(0, 7, 96, 50, 0)
    cursor = LOG_ROWS - 1 + scroll
    for k in range(log_count):
        slot = newest(k)
        first = cursor - entry_rows(slot) + 1
        draw_entry(slot, first)
        cursor = first - 1
        if cursor < 0:
            break
    if scroll > 0:
        clear_row(LOG_Y + (LOG_ROWS - 1) * LH)
        draw_msg(MORE, 28, LOG_Y + (LOG_ROWS - 1) * LH)
    graphics.fill_rect(0, 56, 96, 1, 1)


def draw_chat():
    draw_header()
    draw_log()
    draw_input(PROMPT)


# settings appvar, same layout as the CE version:
# nick, 0, keyboard flag, font pack name, 0, font index ("-" = default font)

def save_cfg():
    file.delete("SAXCFG")
    file.create("SAXCFG", nick_len + 4)
    for i in range(nick_len):
        file.write_byte("SAXCFG", i, nick[i])
    file.write_byte("SAXCFG", nick_len, 0)
    file.write_byte("SAXCFG", nick_len + 1, 0)
    file.write_byte("SAXCFG", nick_len + 2, 45)
    file.write_byte("SAXCFG", nick_len + 3, 0)


def load_cfg():
    global nick_len, nick_changed
    nick_len = 0
    if not file.exists("SAXCFG"):
        return
    size = min(file.size("SAXCFG"), CFG_MAX)
    for i in range(size):
        cfg[i] = file.read_byte("SAXCFG", i)
    # a nick saved by an older version may be longer: keep the first 8 valid characters
    end = 0
    while end < size and cfg[end] != 0:
        end += 1
    for i in range(end):
        if nick_len < NICK_MAX and nick_char_ok(cfg[i], nick_len == 0):
            nick[nick_len] = cfg[i]
            nick_len += 1
    nick_changed = 1 if nick_len > 0 and nick_len != end else 0


# keys

def key_char(key):
    if key > 56:
        return 0
    if mode == 2:
        return KEY_NUMBER[key]
    code = KEY_LOWER[key]
    if mode == 1 and 97 <= code <= 122:
        code -= 32
    return code


def edit_key(key, limit, nick_mode):
    # typing for the chat line and the nick screen
    global text_len, mode, dirty_input
    if key == keyboard.ENTER or key == keyboard.GRAPH:
        return ED_SUBMIT
    dirty_input = 1
    if key == keyboard.ALPHA:
        mode = (mode + 1) % 3
        return ED_CHANGED
    if key == keyboard.DEL:
        if text_len:
            text_len -= 1
        return ED_CHANGED
    code = key_char(key)
    if code == 0:
        dirty_input = 0
        return ED_NONE
    if text_len < limit and (not nick_mode or nick_char_ok(code, text_len == 0)):
        text_in[text_len] = code
        text_len += 1
    return ED_CHANGED


# serial

def send_nick_line():
    serial.write("H ")
    for i in range(nick_len):
        serial.write_byte(nick[i])
    serial.write_byte(10)


def send_text_line():
    serial.write("M ")
    for i in range(text_len):
        serial.write_byte(text_in[i])
    serial.write_byte(10)


def handle_line():
    # R: the bridge (re)opened the port and wants our hello
    if rx_len >= 1 and rx[0] == 82 and (rx_len == 1 or rx[1] == 32):
        if nick_len:
            send_nick_line()
        return
    # "M nick<tab>text" is logged as "nick: text", "S text" as is
    if rx_len < 2 or rx[1] != 32 or (rx[0] != 77 and rx[0] != 83):
        return
    slot = log_start()
    for i in range(2, rx_len):
        if rx[i] == 9:
            log_add(slot, 58)
            log_add(slot, 32)
        else:
            log_add(slot, rx[i])


def poll_serial():
    global linked, hello_sent, rx_len, dirty
    now = serial.connected() if has_usb else 0
    if now and not linked:
        linked = 1
        hello_sent = 0
        rx_len = 0
        log_status(LINKED)
    elif linked and not now:
        linked = 0
        log_status(UNLINKED)
    if not linked:
        return
    if not hello_sent and nick_len:
        send_nick_line()
        hello_sent = 1
    # take everything waiting, so a burst of messages is drawn once
    count = 0
    while count < 512:
        code = serial.read_byte()
        if code < 0:
            break
        count += 1
        if code == 10:
            handle_line()
            rx_len = 0
        elif code != 13 and rx_len < RX_MAX:
            rx[rx_len] = code
            rx_len += 1


# nick screen

def draw_nick_screen(error):
    graphics.fill_rect(0, 0, 96, 64, 0)
    draw_msg(NICK_TITLE, 0, 0)
    graphics.fill_rect(0, 6, 96, 1, 1)
    draw_msg(NICK_HELP1, 0, 10)
    draw_msg(NICK_HELP2, 0, 17)
    draw_msg(NICK_HELP3, 0, 24)
    if error >= 0:
        draw_msg(error, 0, 36)
    graphics.fill_rect(0, 56, 96, 1, 1)
    draw_input(NICK_LABEL)


def prompt_nick():
    # returns 0 if cancelled with no nick
    global text_len, mode, nick_len, dirty_input
    for i in range(nick_len):
        text_in[i] = nick[i]
    text_len = nick_len
    saved_mode = mode
    mode = 0
    error = -1
    draw_nick_screen(error)
    while True:
        poll_serial()
        if dirty_input:
            dirty_input = 0
            draw_input(NICK_LABEL)
        key = keyboard.get()
        if not key:
            continue
        if key == keyboard.CLEAR:
            text_len = 0
            mode = saved_mode
            return 1 if nick_len else 0
        if edit_key(key, NICK_MAX, 1) != ED_SUBMIT:
            continue
        # typing only lets valid characters in, so any nick that isn't empty is valid
        if text_len == 0:
            error = NICK_EMPTY
            draw_nick_screen(error)
            continue
        for i in range(text_len):
            nick[i] = text_in[i]
        nick_len = text_len
        save_cfg()
        text_len = 0
        mode = saved_mode
        return 1


# main

def send_input():
    global text_len, dirty_input
    if text_len == 0:
        log_status(TYPE_FIRST)
        return
    if not linked:
        log_status(KEPT)        # the text is kept
        return
    send_text_line()
    slot = log_start()
    for i in range(nick_len):
        log_add(slot, nick[i])
    log_add(slot, 58)
    log_add(slot, 32)
    for i in range(text_len):
        log_add(slot, text_in[i])
    text_len = 0
    dirty_input = 1


def main():
    global text_len, scroll, dirty, dirty_input, has_usb
    graphics.begin()
    # 0 with USB; a TI-83 Plus has none (serial would use the link port)
    has_usb = 1 if serial.begin(9600) == 0 else 0
    load_cfg()
    if nick_len == 0 and not prompt_nick():
        serial.end()
        graphics.end()
        return
    log_status(WELCOME)
    log_status(PLUG_IN if has_usb else NO_USB)
    if nick_changed:
        save_cfg()
        log_status(SHORTENED)
    dirty = 1
    while True:
        poll_serial()
        key = keyboard.get()
        if key:
            if key == keyboard.CLEAR:
                if text_len == 0:
                    break
                text_len = 0
                dirty_input = 1
            elif key == keyboard.UP:
                if scroll < total_rows() - LOG_ROWS:
                    scroll += 1
                    dirty = 1
            elif key == keyboard.DOWN:
                if scroll > 0:
                    scroll -= 1
                    dirty = 1
            elif key == keyboard.MODE:
                if prompt_nick() and linked:
                    send_nick_line()
                dirty = 1
            elif edit_key(key, 200, 0) == ED_SUBMIT:
                send_input()
        if dirty:
            dirty = 0
            dirty_input = 0
            draw_chat()
        elif dirty_input:
            dirty_input = 0
            draw_input(PROMPT)
    serial.end()
    graphics.end()


main()
