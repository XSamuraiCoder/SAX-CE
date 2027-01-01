/*
 * SAXCE - SAX chat for the TI-84 Plus CE, in C.
 * Akhilesh Gollapudi
 *
 * Needs the SAX-CE bridge on a PC (USB serial). One line each way:
 *   calc -> PC   "H <nick>"  hello      "M <text>"  say something
 *   PC -> calc   "M <nick>\t<text>"  chat   "S <text>"  status   "R"  say hello
 */

#include <fileioc.h>
#include <fontlibc.h>
#include <graphx.h>
#include <srldrvce.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include <ti/getcsc.h>
#include <time.h>

#define NICK_MAX 8
#define WHO_MAX 15
#define TEXT_MAX 200
#define LOG_MAX 24
#define RX_MAX (WHO_MAX + TEXT_MAX + 8)
#define FONTS_MAX 24
#define APPVAR "SAXCFG"

enum { C_BG, C_PANEL, C_LINE, C_TEXT, C_DIM, C_ACCENT, C_OK, C_BAD, C_WARN,
       C_KEY, C_MINE, C_NICK0, C_NICKS = 6, C_COUNT = C_NICK0 + C_NICKS };

static const uint8_t palette_rgb[C_COUNT][3] = {
    {16, 18, 28},    {31, 36, 54},    {52, 60, 86},    {232, 234, 240}, {128, 136, 160},
    {96, 165, 250},  {74, 222, 128},  {248, 113, 113}, {250, 200, 90},  {42, 49, 72},
    {24, 44, 44},
    {125, 190, 255}, {255, 150, 190}, {190, 160, 255}, {255, 176, 100}, {90, 220, 215},
    {215, 225, 110},
};

typedef struct {
    char kind;                  /* 'M' chat, 'S' status, 'E' own message */
    uint8_t who_len, text_len, rows; /* rows 0: not laid out yet */
    char who[WHO_MAX];
    char text[TEXT_MAX];
} entry_t;

static entry_t chatlog[LOG_MAX];
static uint8_t log_head, log_count;
static int scroll;

static char nick[NICK_MAX + 1];
static uint8_t nick_len;
static char input[TEXT_MAX + 1];
static uint8_t input_len;
static uint8_t key_mode;        /* alpha key: 0 abc, 1 ABC, 2 123 */
static bool osk_on;
static uint8_t osk_layer, osk_row = 1, osk_col;
static bool dirty = true;

/* ------------------------------------------------------------ fonts */

static int8_t font_pack = -1;   /* -1: built-in, else n-th FONTPACK appvar */
static uint8_t font_index;
static fontlib_font_t *font;    /* NULL: graphx's built-in font */
static uint8_t line_h = 10;
static uint8_t widths[128];

static const fontlib_font_pack_t *find_pack(int n)
{
    void *pos = NULL;
    const char *name;
    while ((name = ti_DetectVar(&pos, "FONTPACK", OS_TYPE_APPVAR))) {
        if (n-- == 0) {
            uint8_t handle = ti_Open(name, "r");
            if (!handle)
                return NULL;
            const fontlib_font_pack_t *pack = ti_GetDataPtr(handle);
            ti_Close(handle);
            return pack;
        }
    }
    return NULL;
}

static fontlib_font_t *font_at(int pack_n, uint8_t index)
{
    const fontlib_font_pack_t *pack = pack_n < 0 ? NULL : find_pack(pack_n);
    if (!pack || index >= pack->fontCount)
        return NULL;
    fontlib_font_t *f = fontlib_GetFontByIndexRaw(pack, index);
    return f && f->height >= 6 && f->height <= 24 ? f : NULL;
}

static uint8_t clean(char c)
{
    return c >= 32 && c <= 126 ? c : '?';
}

static uint8_t char_w(char c)
{
    return widths[clean(c)];
}

/* also re-run after file writes: font packs in RAM can move */
static void apply_font(void)
{
    font = font_at(font_pack, font_index);
    if (font && !fontlib_SetFont(font, 0))
        font = NULL;
    line_h = font ? fontlib_GetCurrentFontHeight() + 1 : 10;
    for (uint8_t c = 32; c < 127; c++)
        widths[c] = font ? fontlib_GetGlyphWidth(c) : gfx_GetCharWidth(c);
    for (uint8_t c = 32; c < 127; c++)
        if (!widths[c])
            widths[c] = widths['?'];
    for (uint8_t i = 0; i < LOG_MAX; i++)
        chatlog[i].rows = 0;
}

static int draw_char(char c, int x, int y, uint8_t color)
{
    uint8_t code = clean(c);
    if (font && !fontlib_ValidateCodePoint(code))
        code = '?';
    if (font) {
        fontlib_SetForegroundColor(color);
        fontlib_SetCursorPosition(x, y);
        fontlib_DrawGlyph(code);
    } else {
        gfx_SetTextFGColor(color);
        gfx_SetTextXY(x, y);
        gfx_PrintChar(code);
    }
    return x + widths[clean(c)];
}

static int draw_chars(const char *s, int n, int x, int y, uint8_t color)
{
    while (n--)
        x = draw_char(*s++, x, y, color);
    return x;
}

static int draw_str(const char *s, int x, int y, uint8_t color)
{
    return draw_chars(s, strlen(s), x, y, color);
}

static int str_w(const char *s)
{
    int w = 0;
    while (*s)
        w += char_w(*s++);
    return w;
}

/* ------------------------------------------------------------ shapes */

static void box(int x, int y, int w, int h, uint8_t color)
{
    gfx_SetColor(color);
    gfx_FillRectangle(x + 2, y, w - 4, h);
    gfx_FillRectangle(x, y + 2, w, h - 4);
    gfx_FillRectangle(x + 1, y + 1, w - 2, h - 2);
}

/* a small labelled key cap followed by what it does; returns the next x */
static int hint(const char *key, const char *what, int x, int y)
{
    int w = str_w(key) + 6;
    box(x, y - 2, w, line_h + 3, C_KEY);
    draw_str(key, x + 3, y, C_TEXT);
    return draw_str(what, x + w + 3, y, C_DIM) + 7;
}

/* ------------------------------------------------------------ chat log */

static entry_t *log_new(char kind)
{
    entry_t *e = &chatlog[log_head];
    log_head = (log_head + 1) % LOG_MAX;
    if (log_count < LOG_MAX)
        log_count++;
    memset(e, 0, sizeof *e);
    e->kind = kind;
    scroll = 0;
    dirty = true;
    return e;
}

static void log_status(const char *s)
{
    entry_t *e = log_new('S');
    while (*s && e->text_len < TEXT_MAX)
        e->text[e->text_len++] = *s++;
}

#define LEFT 8
#define RIGHT 312

/* Word-wraps an entry; draws its rows that fall inside y0..y1 when y0 >= 0.
   `top` is the y of its first row. Returns the row count. */
static uint8_t layout(const entry_t *e, int top, int y0, int y1)
{
    int x = LEFT;
    uint8_t row = 0;
    uint8_t color = e->kind == 'S' ? C_WARN : C_TEXT;
    bool draw = y0 >= 0;

#define VISIBLE(y) (draw && (y) >= y0 && (y) + line_h <= y1)
    if (e->kind != 'S') {
        uint8_t hash = 0;
        for (uint8_t i = 0; i < e->who_len; i++)
            hash = hash * 31 + e->who[i];
        uint8_t who_color = e->kind == 'E' ? C_OK : C_NICK0 + hash % C_NICKS;
        if (VISIBLE(top)) {
            draw_chars(e->who, e->who_len, x, top, who_color);
            draw_chars(e->who, e->who_len, x + 1, top, who_color); /* bold */
        }
        for (uint8_t i = 0; i < e->who_len; i++)
            x += char_w(e->who[i]);
        x += 7;
    }
    for (uint8_t i = 0; i < e->text_len; i++) {
        char c = e->text[i];
        if (c != ' ' && (i == 0 || e->text[i - 1] == ' ')) {
            int word = 0;
            for (uint8_t j = i; j < e->text_len && e->text[j] != ' '; j++)
                word += char_w(e->text[j]);
            if (x + word > RIGHT && word <= RIGHT - LEFT && x > LEFT) {
                row++;
                x = LEFT;
            }
        }
        if (x + char_w(c) > RIGHT) {
            row++;
            x = LEFT;
            if (c == ' ')
                continue;
        }
        if (VISIBLE(top + row * line_h))
            draw_char(c, x, top + row * line_h, color);
        x += char_w(c);
    }
#undef VISIBLE
    return row + 1;
}

static entry_t *newest(uint8_t k)
{
    return &chatlog[(log_head + LOG_MAX - 1 - k) % LOG_MAX];
}

static uint8_t entry_rows(entry_t *e)
{
    if (!e->rows)
        e->rows = layout(e, 0, -1, -1);
    return e->rows;
}

#define GAP 2                   /* pixels between messages */

static int log_height(void)
{
    int h = 0;
    for (uint8_t k = 0; k < log_count; k++)
        h += entry_rows(newest(k)) * line_h + GAP;
    return h;
}

static void draw_log(int y0, int y1)
{
    int total = log_height(), view = y1 - y0;
    int max_scroll = total > view ? (total - view + line_h - 1) / line_h : 0;
    if (scroll > max_scroll)
        scroll = max_scroll;

    int bottom = y1 + scroll * line_h;
    for (uint8_t k = 0; k < log_count && bottom > y0; k++) {
        entry_t *e = newest(k);
        int h = entry_rows(e) * line_h;
        int top = bottom - h;
        if (e->kind != 'M') {   /* tint own messages, mark status lines */
            /* only beside rows that are drawn: whole ones inside the log */
            int a = top < y0 ? top + (y0 - top + line_h - 1) / line_h * line_h : top - 1;
            int b = bottom > y1 ? top + (y1 - top) / line_h * line_h : bottom;
            if (a < y0)
                a = y0;
            if (b > a) {
                gfx_SetColor(e->kind == 'E' ? C_MINE : C_WARN);
                if (e->kind == 'E')
                    gfx_FillRectangle(3, a, 314, b - a);
                else
                    gfx_FillRectangle(3, a + 1, 2, b - a - 1);
            }
        }
        layout(e, top, y0, y1);
        bottom = top - GAP;
    }

    if (max_scroll) {           /* scroll bar */
        int len = view * view / total;
        if (len < 10)
            len = 10;
        gfx_SetColor(scroll ? C_ACCENT : C_LINE);
        gfx_FillRectangle(316, y0 + (view - len) * (max_scroll - scroll) / max_scroll, 3, len);
    }
}

/* ------------------------------------------------------------ USB serial */

static srl_device_t srl;
static uint8_t srl_buf[2048];
static bool linked;
static bool usb_ok;
static uint8_t hellos_left;     /* repeats until the bridge is heard from */
static clock_t hello_at;

static usb_error_t on_usb(usb_event_t event, void *data, usb_callback_data_t *cb)
{
    usb_error_t err = srl_UsbEventCallback(event, data, cb);
    if (err != USB_SUCCESS)
        return err;
    if (event == USB_DEVICE_CONNECTED_EVENT && !(usb_GetRole() & USB_ROLE_DEVICE))
        usb_ResetDevice(data);
    if (event == USB_HOST_CONFIGURE_EVENT) {
        usb_device_t host = usb_FindDevice(NULL, NULL, USB_SKIP_HUBS);
        if (host) {
            if (linked)
                srl_Close(&srl);
            linked = srl_Open(&srl, host, srl_buf, sizeof srl_buf, SRL_INTERFACE_ANY, 115200)
                     == SRL_SUCCESS;
        }
    }
    if (event == USB_DEVICE_DISCONNECTED_EVENT && linked && data == srl.dev) {
        srl_Close(&srl);
        linked = false;
    }
    return USB_SUCCESS;
}

static void send_line(char kind, const char *s, uint8_t n)
{
    static char out[TEXT_MAX + 4];
    if (!linked)
        return;
    out[0] = kind;
    out[1] = ' ';
    memcpy(out + 2, s, n);
    out[n + 2] = '\n';
    int len = n + 3, sent = 0;
    for (unsigned int tries = 0; sent < len && tries < 5000; tries++) {
        usb_HandleEvents();
        int got = srl_Write(&srl, out + sent, len - sent);
        if (got < 0)
            break;
        sent += got;
    }
}

static void send_hello(void)
{
    if (nick_len)
        send_line('H', nick, nick_len);
    hello_at = clock();
}

static void handle_line(const char *line, int n)
{
    if (n)
        hellos_left = 0;        /* the bridge is there */
    if (n >= 1 && line[0] == 'R' && (n == 1 || line[1] == ' ')) {
        send_hello();
        return;
    }
    if (n < 2 || line[1] != ' ' || (line[0] != 'M' && line[0] != 'S'))
        return;
    entry_t *e = log_new(line[0]);
    int i = 2;
    if (line[0] == 'M') {
        int tab = 2;
        while (tab < n && line[tab] != '\t')
            tab++;
        if (tab < n) {
            for (; i < tab && e->who_len < WHO_MAX; i++)
                e->who[e->who_len++] = clean(line[i]);
            i = tab + 1;
        } else {
            e->who[e->who_len++] = '?';
        }
    }
    for (; i < n && e->text_len < TEXT_MAX; i++)
        e->text[e->text_len++] = clean(line[i]);
}

static void poll_serial(void)
{
    static char rx[RX_MAX];
    static int rx_len;
    static bool was_linked;

    if (!usb_ok)
        return;
    usb_HandleEvents();
    if (linked != was_linked) {
        was_linked = linked;
        rx_len = 0;
        log_status(linked ? "USB connected" : "USB disconnected");
        hellos_left = linked ? 10 : 0;
        send_hello();
    }
    if (!linked)
        return;
    /* a hello sent before the computer opens the port is lost: say it again */
    if (hellos_left && clock() - hello_at >= CLOCKS_PER_SEC) {
        hellos_left--;
        send_hello();
    }
    char chunk[64];
    /* capped so keys still get read during a flood */
    for (uint8_t pass = 0; pass < 16; pass++) {
        int got = srl_Read(&srl, chunk, sizeof chunk);
        if (got <= 0)
            break;
        for (int i = 0; i < got; i++) {
            if (chunk[i] == '\n') {
                handle_line(rx, rx_len);
                rx_len = 0;
            } else if (chunk[i] != '\r' && rx_len < RX_MAX) {
                rx[rx_len++] = chunk[i];
            }
        }
    }
}

/* ------------------------------------------------------------ settings */

/* nick, 0, keyboard flag, then "-", 0 (built-in font) or "#", '0'+pack, 0, index:
   the same layout the Python version of SAXCE writes */
static void save_cfg(void)
{
    uint8_t data[NICK_MAX + 6], n = nick_len;
    memcpy(data, nick, n);
    data[n++] = 0;
    data[n++] = osk_on;
    if (font_pack < 0) {
        data[n++] = '-';
        data[n++] = 0;
    } else {
        data[n++] = '#';
        data[n++] = '0' + font_pack;
        data[n++] = 0;
        data[n++] = font_index;
    }
    uint8_t handle = ti_Open(APPVAR, "w");
    if (handle) {
        ti_Write(data, 1, n, handle);
        ti_Close(handle);
    }
    apply_font();
}

static bool nick_char_ok(char c, bool first)
{
    if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c && strchr("[]\\`_^{|}", c)))
        return true;
    return !first && ((c >= '0' && c <= '9') || c == '-');
}

static void load_cfg(void)
{
    uint8_t data[40];
    uint8_t handle = ti_Open(APPVAR, "r");
    if (!handle)
        return;
    int size = ti_Read(data, 1, sizeof data, handle), at = 0;
    ti_Close(handle);
    for (; at < size && data[at]; at++)
        if (nick_len < NICK_MAX && nick_char_ok(data[at], !nick_len))
            nick[nick_len++] = data[at];
    at++;
    if (at < size)
        osk_on = data[at++] != 0;
    if (at + 3 < size && data[at] == '#' && data[at + 1] >= '0' && !data[at + 2]) {
        font_pack = data[at + 1] - '0';
        font_index = data[at + 3];
    }
}

/* y=: the next font of any font pack on the calculator, then the built-in one */
static void next_font(void)
{
    int8_t packs[FONTS_MAX];
    uint8_t indexes[FONTS_MAX], count = 0, pos;

    for (int n = 0; n < 40; n++) {
        const fontlib_font_pack_t *pack = find_pack(n);
        if (!pack)
            break;
        for (uint8_t i = 0; i < pack->fontCount && count < FONTS_MAX - 1; i++)
            if (font_at(n, i)) {
                packs[count] = n;
                indexes[count++] = i;
            }
    }
    if (!count && !font) {
        log_status("No font packs found");
        return;
    }
    packs[count] = -1;
    indexes[count++] = 0;
    for (pos = 0; pos < count - 1; pos++)
        if (packs[pos] == font_pack && indexes[pos] == font_index)
            break;
    /* the current font, if found; else pos is the built-in one */
    pos = (pos + 1) % count;
    font_pack = packs[pos];
    font_index = indexes[pos];
    save_cfg();

    const char *family = font ? "unnamed" : "built-in";
    const fontlib_font_pack_t *pack = font ? find_pack(font_pack) : NULL;
    if (pack && pack->metadata) {
        const char *base = (const char *)pack;
        const fontlib_metadata_t *meta = (const void *)(base + pack->metadata);
        if (meta->font_family_name)
            family = base + meta->font_family_name;
    }
    entry_t *e = log_new('S');
    const char *parts[2] = {"Font: ", family};
    for (uint8_t p = 0; p < 2; p++)
        for (const char *s = parts[p]; *s && e->text_len < 40; s++)
            e->text[e->text_len++] = clean(*s);
    uint8_t h = font ? font->height : 8;
    e->text[e->text_len++] = ' ';
    if (h >= 10)
        e->text[e->text_len++] = '0' + h / 10;
    e->text[e->text_len++] = '0' + h % 10;
    e->text[e->text_len++] = 'p';
    e->text[e->text_len++] = 'x';
}

/* ------------------------------------------------------------ keys */

/* what each key types, by scan code, in letter and number mode */
static const char key_lower[57] = {
    [10] = '"', 'w', 'r', 'm', 'h', [17] = '?', '\'', 'v', 'q', 'l', 'g', ',', [25] = '.', 'z',
    'u', 'p', 'k', 'f', 'c', [33] = ' ', 'y', 't', 'o', 'j', 'e', 'b', [42] = 'x', 's', 'n',
    'i', 'd', 'a',
};
static const char key_number[57] = {
    [10] = '+', '-', '*', '/', '^', [17] = '-', '3', '6', '9', ')', '>', '$', [25] = '.', '2',
    '5', '8', '(', '<', '#', [33] = '0', '1', '4', '7', ',', '=', '@', [42] = ':', '_', ';',
    '%', '&', '!',
};

static const char *const osk_keys[3][4] = {
    {"1234567890", "qwertyuiop", "asdfghjkl'", "zxcvbnm,.?"},
    {"1234567890", "QWERTYUIOP", "ASDFGHJKL\"", "ZXCVBNM;:!"},
    {"!@#$%^&*()", "-_=+[]{}\\|", "~`<>/;:\"'?", ".,0123456@"},
};
static const char *const osk_special[5] = {"Shift", "Sym", "Space", "Del", "Send"};
static const int osk_special_x[6] = {0, 64, 112, 224, 272, 320};

static int osk_x(uint8_t row, uint8_t col)
{
    return row < 4 ? col * 32 : osk_special_x[col];
}

static uint8_t osk_cols(uint8_t row)
{
    return row < 4 ? 10 : 5;
}

static void osk_move_row(int step)
{
    int center = (osk_x(osk_row, osk_col) + osk_x(osk_row, osk_col + 1)) / 2;
    osk_row = (osk_row + step + 5) % 5;
    osk_col = 0;
    while (osk_col + 1 < osk_cols(osk_row) && osk_x(osk_row, osk_col + 1) <= center)
        osk_col++;
}

static void type(char c, uint8_t limit, bool is_nick)
{
    if (c && input_len < limit && (!is_nick || nick_char_ok(c, !input_len)))
        input[input_len++] = c;
}

/* shared by the chat box and the nick screen; true when the text is submitted */
static bool edit_key(uint8_t key, uint8_t limit, bool is_nick)
{
    if (key == sk_2nd) {
        osk_on = !osk_on;
        save_cfg();
        return false;
    }
    if (key == sk_Graph)
        return true;
    if (key == sk_Del) {
        if (input_len)
            input_len--;
        return false;
    }
    if (osk_on) {
        uint8_t cols = osk_cols(osk_row);
        if (key == sk_Left)
            osk_col = (osk_col + cols - 1) % cols;
        else if (key == sk_Right)
            osk_col = (osk_col + 1) % cols;
        else if (key == sk_Up)
            osk_move_row(-1);
        else if (key == sk_Down)
            osk_move_row(1);
        else if (key == sk_Enter) {
            if (osk_row < 4)
                type(osk_keys[osk_layer][osk_row][osk_col], limit, is_nick);
            else if (osk_col == 0)
                osk_layer = osk_layer == 1 ? 0 : 1;
            else if (osk_col == 1)
                osk_layer = osk_layer == 2 ? 0 : 2;
            else if (osk_col == 2)
                type(' ', limit, is_nick);
            else if (osk_col == 3) {
                if (input_len)
                    input_len--;
            } else
                return true;
        }
    } else if (key == sk_Enter) {
        return true;
    }
    if (key == sk_Alpha) {
        key_mode = (key_mode + 1) % 3;
    } else if (key < 57) {
        char c = key_mode == 2 ? key_number[key] : key_lower[key];
        if (key_mode == 1 && c >= 'a' && c <= 'z')
            c -= 32;
        type(c, limit, is_nick);
    }
    return false;
}

/* ------------------------------------------------------------ screens */

static int row_h(void)
{
    return line_h + 6 > 18 ? line_h + 6 : 18;
}

static void draw_osk(int top)
{
    int h = row_h();
    for (uint8_t row = 0; row < 5; row++) {
        for (uint8_t col = 0; col < osk_cols(row); col++) {
            int x = osk_x(row, col), w = osk_x(row, col + 1) - x, y = top + row * h;
            bool sel = row == osk_row && col == osk_col;
            bool held = row == 4 && ((col == 0 && osk_layer == 1) || (col == 1 && osk_layer == 2));
            box(x + 1, y + 1, w - 2, h - 2, sel ? C_ACCENT : held ? C_LINE : C_KEY);
            uint8_t fore = sel ? C_BG : C_TEXT;
            int ty = y + (h - line_h + 1) / 2;
            if (row < 4) {
                char c = osk_keys[osk_layer][row][col];
                draw_char(c, x + (w - char_w(c)) / 2, ty, fore);
            } else {
                draw_str(osk_special[col], x + (w - str_w(osk_special[col])) / 2, ty, fore);
            }
        }
    }
}

/* the text box: label, as much of the end of the input as fits, cursor, key mode */
static void draw_input(int y)
{
    static const char *const modes[3] = {"abc", "ABC", "123"};
    int h = line_h + 7;
    box(3, y, 314, h, C_PANEL);
    int ty = y + 4;
    int x = draw_str(">", 9, ty, C_ACCENT) + 5;
    int pill = str_w(modes[key_mode]) + 8;
    box(313 - pill, y + 2, pill, h - 4, C_KEY);
    draw_str(modes[key_mode], 317 - pill, ty, C_WARN);
    int room = 313 - pill - 8 - x, w = 0, first = input_len;
    while (first && w + char_w(input[first - 1]) <= room)
        w += char_w(input[--first]);
    x = draw_chars(input + first, input_len - first, x, ty, C_TEXT);
    gfx_SetColor(C_ACCENT);
    gfx_FillRectangle(x + 1, ty - 1, 2, line_h);
}

static void draw_header(const char *title)
{
    int h = line_h + 7;
    gfx_SetColor(C_PANEL);
    gfx_FillRectangle(0, 0, 320, h);
    gfx_SetColor(C_ACCENT);
    gfx_FillRectangle(0, h, 320, 1);
    int w = str_w(title) + 11;
    box(3, 2, w, h - 4, C_ACCENT);
    draw_str(title, 9, 4, C_BG);
    draw_chars(nick, nick_len, w + 10, 4, C_TEXT);

    const char *state = linked ? "online" : "offline";
    int x = 314 - str_w(state);
    draw_str(state, x, 4, linked ? C_OK : C_BAD);
    gfx_SetColor(linked ? C_OK : C_BAD);
    gfx_FillCircle(x - 8, h / 2, 3);
}

static void draw_chat(void)
{
    gfx_FillScreen(C_BG);
    draw_header("SAX");
    int bottom = osk_on ? 240 - 5 * row_h() : 240 - line_h - 6;
    int input_y = bottom - line_h - 9;
    draw_log(line_h + 11, input_y - 3);
    draw_input(input_y);
    if (osk_on) {
        draw_osk(bottom);
    } else {
        int y = 240 - line_h - 2;
        int x = hint("2nd", "keys", 3, y);
        x = hint("graph", "send", x, y);
        x = hint("y=", "font", x, y);
        hint("mode", "nick", x, y);
    }
    gfx_SwapDraw();
}

static void draw_nick_screen(const char *error)
{
    static const char *const help[3] = {
        "Pick a nickname (max 8)", "a-z 0-9 - _ [ ] { } | ^ `", "can't start with 0-9 or -",
    };
    gfx_FillScreen(C_BG);
    draw_header("SAX");
    int y = line_h + 14;
    for (uint8_t i = 0; i < 3; i++, y += line_h + 1)
        draw_str(help[i], (320 - str_w(help[i])) / 2, y, i ? C_DIM : C_TEXT);
    draw_input(y + 3);
    y += line_h + 14;
    if (error)
        draw_str(error, (320 - str_w(error)) / 2, y, C_BAD);
    if (osk_on) {
        draw_osk(240 - 5 * row_h());
    } else {
        y = 240 - line_h - 2;
        int x = hint("enter", "save", 3, y);
        x = hint("clear", "cancel", x, y);
        hint("2nd", "keys", x, y);
    }
    gfx_SwapDraw();
}

/* false if cancelled with no nickname to fall back on */
static bool prompt_nick(void)
{
    static char draft[TEXT_MAX];
    uint8_t draft_len = input_len, saved_mode = key_mode;
    const char *error = NULL;
    bool done = false;

    memcpy(draft, input, input_len);
    memcpy(input, nick, nick_len);
    input_len = nick_len;
    key_mode = 0;
    dirty = true;
    while (!done) {
        poll_serial();
        if (dirty) {
            dirty = false;
            draw_nick_screen(error);
        }
        uint8_t key = os_GetCSC();
        if (!key)
            continue;
        dirty = true;
        if (key == sk_Clear)
            break;
        if (!edit_key(key, NICK_MAX, true))
            continue;
        bool ok = input_len && input_len <= NICK_MAX;
        for (uint8_t i = 0; ok && i < input_len; i++)
            ok = nick_char_ok(input[i], !i);
        if (ok) {
            memcpy(nick, input, input_len);
            nick_len = input_len;
            save_cfg();
            send_hello();
            done = true;
        } else {
            error = input_len ? "Invalid nickname" : "Enter a nickname";
        }
    }
    memcpy(input, draft, draft_len);
    input_len = draft_len;
    key_mode = saved_mode;
    dirty = true;
    return nick_len != 0;
}

static void send_input(void)
{
    if (!input_len) {
        log_status("Nothing to send");
    } else if (!linked) {
        log_status("Not connected");    /* the text is kept */
    } else {
        send_line('M', input, input_len);
        entry_t *e = log_new('E');
        memcpy(e->who, nick, nick_len);
        e->who_len = nick_len;
        memcpy(e->text, input, input_len);
        e->text_len = input_len;
        input_len = 0;
    }
}

int main(void)
{
    gfx_Begin();
    for (uint8_t i = 0; i < C_COUNT; i++)
        gfx_palette[i] = gfx_RGBTo1555(palette_rgb[i][0], palette_rgb[i][1], palette_rgb[i][2]);
    gfx_SetDrawBuffer();
    gfx_SetTextTransparentColor(255);
    gfx_SetTextBGColor(255);
    fontlib_SetTransparency(true);
    fontlib_SetFirstPrintableCodePoint(32);

    load_cfg();
    apply_font();
    usb_ok = usb_Init(on_usb, NULL, srl_GetCDCStandardDescriptors(), USB_DEFAULT_INIT_FLAGS)
             == USB_SUCCESS;

    if (nick_len || prompt_nick()) {
        log_status("SAXCE v2.0");
        log_status(usb_ok ? "Connect to the bridge to chat" : "USB failed to start");
        for (;;) {
            poll_serial();
            uint8_t key = os_GetCSC();
            if (key) {
                dirty = true;
                if (key == sk_Clear) {
                    if (!input_len)
                        break;
                    input_len = 0;
                } else if (!osk_on && key == sk_Up) {
                    scroll++;           /* draw_log clamps it */
                } else if (!osk_on && key == sk_Down) {
                    if (scroll)
                        scroll--;
                } else if (key == sk_Yequ) {
                    next_font();
                } else if (key == sk_Mode) {
                    prompt_nick();
                } else if (edit_key(key, TEXT_MAX, false)) {
                    send_input();
                }
            }
            if (dirty) {
                dirty = false;
                draw_chat();
            }
        }
    }

    usb_Cleanup();
    gfx_End();
    return 0;
}
