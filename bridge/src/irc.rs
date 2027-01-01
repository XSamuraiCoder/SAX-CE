//! #cemetech on EFnet, which Cemetech's bot relays to SAX.

use crate::net::{self, Backoff, Event, NetState, Stream};
use crate::text::{irc_nick, strip_formatting, unwrap_relay};
use std::io::{self, Read, Write};
use std::time::{Duration, Instant};

const MAX_PENDING: usize = 20;

pub struct Irc {
    server: String,
    port: u16,
    tls: bool,
    channel: String,
    wanted: String,
    current: String,
    attempt: u32,
    joined: bool,
    stream: Option<Box<dyn Stream>>,
    buf: Vec<u8>,
    pending: Vec<String>,
    last_flush: Instant,
    backoff: Backoff,
    out: Vec<Event>,
}

impl Irc {
    pub fn new(server: String, port: u16, tls: bool, channel: String, nick: String) -> Self {
        Irc {
            server, port, tls, channel,
            wanted: nick,
            current: String::new(),
            attempt: 0,
            joined: false,
            stream: None,
            buf: Vec::new(),
            pending: Vec::new(),
            last_flush: Instant::now() - Duration::from_secs(1),
            backoff: Backoff::new(),
            out: Vec::new(),
        }
    }

    pub fn events(&mut self) -> Vec<Event> {
        std::mem::take(&mut self.out)
    }

    fn status(&mut self, text: impl Into<String>) {
        self.out.push(Event::Status(text.into()));
    }

    fn net(&mut self, state: NetState, detail: impl Into<String>) {
        self.out.push(Event::Net(state, detail.into()));
    }

    pub fn connect(&mut self) {
        self.joined = false;
        self.current.clear();
        self.attempt = 0;
        self.buf.clear();
        self.backoff.started();
        self.net(NetState::Connecting, format!("{}:{}", self.server, self.port));
        self.status(format!("Connecting to {}...", self.server));
        match net::connect(&self.server, self.port, self.tls) {
            Ok(s) => {
                self.stream = Some(s);
                self.send(&format!("NICK {}", irc_nick(&self.wanted, 0)));
                self.send("USER saxce 0 * :SAX-CE TI-84 Plus CE bridge");
            }
            Err(e) => self.closed(&e.to_string()),
        }
    }

    fn send(&mut self, line: &str) {
        let Some(s) = self.stream.as_mut() else { return };
        // one message, one IRC line
        let line = line.replace('\r', "").replace('\n', " ") + "\r\n";
        if let Err(e) = s.write_all(line.as_bytes()).and_then(|_| s.flush()) {
            self.closed(&e.to_string());
        }
    }

    fn closed(&mut self, why: &str) {
        self.stream = None;
        self.joined = false;
        let d = self.backoff.next();
        self.net(NetState::Down, format!("{why}; retrying in {d}s"));
        self.status(format!("IRC: {why}. Retrying in {d}s."));
    }

    pub fn stop(&mut self) {
        self.send("QUIT :SAX-CE bridge closing");
        self.stream = None;
        self.joined = false;
    }

    pub fn set_nick(&mut self, nick: &str) {
        self.wanted = nick.to_string();
        self.attempt = 0;
        self.send(&format!("NICK {}", irc_nick(nick, 0)));
    }

    pub fn say(&mut self, text: String) {
        if self.joined && self.pending.is_empty() {
            self.deliver(text);
        } else if self.pending.len() >= MAX_PENDING {
            self.status("Queue full; message dropped.");
        } else {
            self.pending.push(text);
            self.status(format!("Queued; sends when joined ({} waiting).", self.pending.len()));
        }
    }

    fn deliver(&mut self, text: String) {
        self.send(&format!("PRIVMSG {} :{text}", self.channel));
        self.out.push(Event::Chat { who: self.current.clone(), text, mine: true });
    }

    pub fn step(&mut self) {
        if self.stream.is_none() {
            if self.backoff.due() {
                self.connect();
            }
            std::thread::sleep(Duration::from_millis(50));
            return;
        }
        // queued messages go about one a second, so it isn't seen as a flood
        if self.joined && !self.pending.is_empty() && self.last_flush.elapsed() >= Duration::from_secs(1) {
            let text = self.pending.remove(0);
            self.deliver(text);
            self.last_flush = Instant::now();
        }
        let Some(s) = self.stream.as_mut() else { return };
        let mut data = [0u8; 4096];
        match s.read(&mut data) {
            Ok(0) => return self.closed("connection closed"),
            Ok(n) => self.buf.extend_from_slice(&data[..n]),
            Err(e) if matches!(e.kind(), io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut) => return,
            Err(e) => return self.closed(&e.to_string()),
        }
        while let Some(end) = self.buf.windows(2).position(|w| w == b"\r\n") {
            let raw: Vec<u8> = self.buf.drain(..end + 2).collect();
            self.line(&String::from_utf8_lossy(&raw[..end]));
        }
        if self.buf.len() > 65536 {
            self.buf.clear();
        }
    }

    fn line(&mut self, line: &str) {
        let (prefix, line) = match line.strip_prefix(':') {
            Some(rest) => rest.split_once(' ').unwrap_or((rest, "")),
            None => ("", line),
        };
        let sender = prefix.split('!').next().unwrap_or("").to_string();
        let (cmd, rest) = line.split_once(' ').unwrap_or((line, ""));
        let ch = self.channel.clone();
        let from_me = sender.eq_ignore_ascii_case(&self.current);
        match cmd {
            "PING" => self.send(&format!("PONG {rest}")),
            "NOTICE" if rest.contains("Checking Ident") => {
                self.status("Signing on (the server checks ident; ~15s)...")
            }
            "001" => {
                self.current = rest.split(' ').next().unwrap_or("").to_string();
                if !self.current.eq_ignore_ascii_case(&self.wanted) {
                    self.status(format!("Your nick {} was taken; using {}.", self.wanted, self.current));
                }
                self.net(NetState::Connecting, format!("joining {ch}"));
                self.send(&format!("JOIN {ch}"));
            }
            "432" | "433" | "436" => {
                self.attempt += 1;
                if self.attempt > 9 {
                    self.status("No free IRC nick; pick another nickname on the calculator.");
                } else {
                    let nick = irc_nick(&self.wanted, self.attempt);
                    self.send(&format!("NICK {nick}"));
                }
            }
            "NICK" if from_me => self.current = rest.trim_start_matches(':').to_string(),
            "471" | "473" | "474" | "475" | "403" | "405" => {
                let reason = rest.split_once(" :").map_or(rest, |r| r.1).to_string();
                self.net(NetState::Down, format!("can't join {ch}: {reason}"));
                self.status(format!("Can't join {ch}: {reason}"));
            }
            "JOIN" if from_me => {
                self.joined = true;
                let as_who = format!("{ch} as {}", self.current);
                self.net(NetState::Joined, as_who.clone());
                self.status(format!("Joined {as_who}."));
            }
            "PRIVMSG" => {
                let Some((target, text)) = rest.split_once(" :") else { return };
                if !target.eq_ignore_ascii_case(&ch) {
                    return;
                }
                let text = match text.strip_prefix("\x01ACTION ").and_then(|t| t.strip_suffix('\x01')) {
                    Some(action) => format!("* {action}"),
                    None if text.starts_with('\x01') => return,
                    None => text.to_string(),
                };
                let (who, text) = unwrap_relay(&sender, &strip_formatting(&text));
                self.out.push(Event::Chat { who, text, mine: false });
            }
            "ERROR" => self.status(rest.trim_start_matches(':').to_string()),
            _ => {}
        }
    }
}
