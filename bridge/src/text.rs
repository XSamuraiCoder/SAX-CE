//! What may go to the calculator and to IRC.

pub const NICK_MAX: usize = 8; // the calculator's limit
pub const NICKLEN: usize = 9; // EFnet's
pub const WHO_MAX: usize = 15;
pub const TEXT_MAX: usize = 200;

/// Printable ASCII only (the calculator's font), cut to `limit`.
pub fn ascii_clean(s: &str, limit: usize) -> String {
    s.chars()
        .take(limit)
        .map(|c| match c {
            ' '..='~' => c,
            '\t' => ' ',
            _ => '?',
        })
        .collect()
}

fn nick_ok(c: char, first: bool) -> bool {
    c.is_ascii_alphabetic() || "[]\\`_^{|}".contains(c) || (!first && (c.is_ascii_digit() || c == '-'))
}

fn nick_chars(s: &str, limit: usize) -> String {
    let mut out = String::new();
    for c in s.chars() {
        if out.len() < limit && nick_ok(c, out.is_empty()) {
            out.push(c);
        }
    }
    out
}

/// A nickname as the calculator keeps it.
pub fn calc_nick(s: &str) -> String {
    nick_chars(s, NICK_MAX)
}

/// A nick IRC accepts; `attempt` > 0 adds a digit.
pub fn irc_nick(nick: &str, attempt: u32) -> String {
    let mut base = nick_chars(nick, usize::MAX);
    if base.is_empty() {
        base = "ceuser".into();
    }
    let tail = if attempt == 0 { String::new() } else { attempt.to_string() };
    base.truncate(NICKLEN - tail.len());
    base + &tail
}

/// Remove mIRC colour, bold and underline codes.
pub fn strip_formatting(text: &str) -> String {
    let mut out = String::new();
    let mut it = text.chars().peekable();
    while let Some(c) = it.next() {
        match c {
            '\x03' => {
                let digits = |it: &mut std::iter::Peekable<std::str::Chars>| {
                    let mut n = 0;
                    while n < 2 && it.peek().is_some_and(char::is_ascii_digit) {
                        it.next();
                        n += 1;
                    }
                    n
                };
                if digits(&mut it) > 0 && it.peek() == Some(&',') {
                    let mut ahead = it.clone();
                    ahead.next();
                    if ahead.peek().is_some_and(char::is_ascii_digit) {
                        it.next();
                        digits(&mut it);
                    }
                }
            }
            '\x02' | '\x0f' | '\x16' | '\x1d' | '\x1f' => {}
            _ => out.push(c),
        }
    }
    out
}

/// SAX users relayed by the bot ("saxjax") show under their own name.
pub fn unwrap_relay(sender: &str, text: &str) -> (String, String) {
    let keep = (sender.to_string(), text.to_string());
    if !["saxjax", "sax"].contains(&sender.to_ascii_lowercase().as_str()) {
        return keep;
    }
    let mut t = text;
    if t.starts_with('(') {
        if let Some((_, rest)) = t.split_once(") ") {
            t = rest;
        }
    }
    for (open, close) in [('[', "] "), ('<', "> ")] {
        if let Some(inner) = t.strip_prefix(open) {
            if let Some((who, msg)) = inner.split_once(close) {
                if !who.is_empty() && !who.contains(' ') {
                    return (who.into(), msg.into());
                }
            }
        }
    }
    keep
}
