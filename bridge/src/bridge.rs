//! Calculator <-> chat, on its own thread.
//!
//! Calculator protocol, one line each way:
//!   calc -> PC  "H <nick>" hello    "M <text>" say something
//!   PC -> calc  "M <nick>\t<text>" chat  "S <text>" status  "R" please say hello

use crate::config::Config;
use crate::irc::Irc;
use crate::net::{CalcState, Event, NetState};
use crate::serial::{self, Port};
use crate::text::{ascii_clean, calc_nick, TEXT_MAX, WHO_MAX};
use crate::xmpp::Xmpp;
use serde_json::Value;
use std::io;
use std::sync::mpsc::{self, Receiver, Sender};
use std::sync::{Arc, Mutex};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

pub type OpenPort = Box<dyn FnMut(&str) -> io::Result<Box<dyn Port>> + Send>;
pub type FetchParams = Box<dyn FnMut(&str, &str) -> Result<Value, String> + Send>;
pub type OnEvent = Box<dyn FnMut(Event) + Send>;

pub enum Command {
    Say(String),
    Serial(String), // a port; "" = find the calculator
    SerialOff,
    Stop,
}

/// The open port, shared with the Handle so stopping can close it at once,
/// even while the bridge thread is stuck connecting.
#[derive(Default)]
struct Slot {
    port: Option<Box<dyn Port>>,
    stopped: bool,
}

type SharedSlot = Arc<Mutex<Slot>>;

pub struct Handle {
    slot: SharedSlot,
    pub commands: Sender<Command>,
    thread: Option<JoinHandle<()>>,
}

impl Handle {
    pub fn send(&self, c: Command) {
        let _ = self.commands.send(c);
    }
}

impl Drop for Handle {
    fn drop(&mut self) {
        self.send(Command::Stop);
        if let Ok(mut s) = self.slot.lock() {
            s.stopped = true;
            s.port = None; // release the calculator now
        }
        // a connect attempt can block for 20 s; don't hold the window up for it
        if let Some(t) = self.thread.take() {
            let end = Instant::now() + Duration::from_secs(3);
            while !t.is_finished() && Instant::now() < end {
                std::thread::sleep(Duration::from_millis(20));
            }
        }
    }
}

pub fn start(cfg: Config, password: String, on_event: OnEvent) -> Handle {
    start_with(cfg, password, on_event, Box::new(serial::open), Box::new(crate::web::connection_params))
}

pub fn start_with(cfg: Config, password: String, on_event: OnEvent, open: OpenPort,
                  fetch: FetchParams) -> Handle {
    let (commands, rx) = mpsc::channel();
    let slot = SharedSlot::default();
    let bridge = Bridge {
        cfg, on_event, open, xmpp: None, irc: None, slot: slot.clone(), buf: Vec::new(), greeted: false,
        nick: String::new(), early_nick: String::new(), last_ask: Instant::now() - Duration::from_secs(1),
        next_scan: Instant::now(), want_serial: true, joined: None, last_error: String::new(),
    };
    let thread = std::thread::spawn(move || bridge.run(rx, password, fetch));
    Handle { slot, commands, thread: Some(thread) }
}

struct Bridge {
    cfg: Config,
    on_event: OnEvent,
    open: OpenPort,
    xmpp: Option<Xmpp>,
    irc: Option<Irc>,
    slot: SharedSlot,
    buf: Vec<u8>,
    greeted: bool,
    nick: String,
    early_nick: String,
    last_ask: Instant,
    next_scan: Instant,
    want_serial: bool,
    joined: Option<String>, // what we're connected to, while we are
    last_error: String,
}

impl Bridge {
    fn emit(&mut self, e: Event) {
        (self.on_event)(e)
    }

    fn log(&mut self, text: impl Into<String>) {
        self.emit(Event::Log(text.into()));
    }

    /// Shown on the PC and on the calculator.
    fn status(&mut self, text: &str) {
        self.emit(Event::Status(text.into()));
        self.calc_write(&format!("S {}", ascii_clean(text, TEXT_MAX)));
    }

    fn run(mut self, rx: Receiver<Command>, password: String, mut fetch: FetchParams) {
        self.log("Waiting for the calculator (run SAXCE and plug it in)...");
        let n = calc_nick(&self.cfg.str("last_nick"));
        if self.cfg.str("network") != "irc" {
            self.xmpp_start(password, &mut fetch);
        } else if !n.is_empty() {
            // IRC takes a while to sign on to, so start now as the last nick
            self.early_nick = n.clone();
            self.log(format!("Signing on early as {n} (last used nick)."));
            self.irc_start(n);
        }
        'running: loop {
            loop {
                match rx.try_recv() {
                    Ok(Command::Say(t)) => self.pc_say(&t),
                    Ok(Command::Serial(port)) => {
                        self.serial_close(None);
                        self.cfg.set("port", port);
                        self.want_serial = true;
                        self.next_scan = Instant::now();
                    }
                    Ok(Command::SerialOff) => {
                        self.want_serial = false;
                        self.serial_close(Some("Calculator disconnected (by you)."));
                    }
                    Ok(Command::Stop) | Err(mpsc::TryRecvError::Disconnected) => break 'running,
                    Err(mpsc::TryRecvError::Empty) => break,
                }
            }
            self.serial_step();
            if let Some(x) = self.xmpp.as_mut() {
                x.step();
            } else if let Some(i) = self.irc.as_mut() {
                i.step();
            } else {
                std::thread::sleep(Duration::from_millis(50));
            }
            self.forward();
        }
        if let Some(x) = self.xmpp.as_mut() {
            x.stop();
        }
        if let Some(i) = self.irc.as_mut() {
            i.stop();
        }
        self.forward();
        self.serial_close(None);
        self.emit(Event::Net(NetState::Off, String::new()));
        self.log("Bridge stopped.");
    }

    /// Pass on what the chat connection reported.
    fn forward(&mut self) {
        let mut events = Vec::new();
        if let Some(x) = self.xmpp.as_mut() {
            events.extend(x.events());
        }
        if let Some(i) = self.irc.as_mut() {
            events.extend(i.events());
        }
        for e in events {
            match e {
                Event::Status(s) => self.status(&s),
                Event::Chat { who, text, mine } => {
                    if !mine {
                        let line = format!("M {}\t{}", ascii_clean(&who, WHO_MAX), ascii_clean(&text, TEXT_MAX));
                        self.calc_write(&line);
                    }
                    self.emit(Event::Chat { who, text, mine });
                }
                Event::Net(state, detail) => {
                    self.joined = (state == NetState::Joined).then(|| detail.clone());
                    self.emit(Event::Net(state, detail));
                }
                other => self.emit(other),
            }
        }
    }

    fn calc_write(&mut self, line: &str) {
        let sent = match self.slot.lock().unwrap().port.as_mut() {
            Some(p) => p.send(format!("{line}\n").as_bytes()),
            None => return,
        };
        if sent.is_err() {
            self.serial_close(Some("Calculator unplugged."));
        }
    }

    fn serial_close(&mut self, why: Option<&str>) {
        if self.slot.lock().unwrap().port.take().is_none() {
            return;
        }
        self.greeted = false;
        self.emit(Event::Calc(CalcState::Off, why.unwrap_or("").into()));
        if let Some(why) = why {
            self.log(why);
        }
    }

    fn find_port(&self) -> Option<String> {
        let wanted = self.cfg.str("port");
        if !wanted.is_empty() {
            return Some(wanted);
        }
        serial::list(&self.cfg.0["extra_usb_ids"]).into_iter().find(|p| p.2).map(|p| p.0)
    }

    fn serial_step(&mut self) {
        if self.slot.lock().unwrap().port.is_none() {
            if !self.want_serial || Instant::now() < self.next_scan {
                return;
            }
            self.next_scan = Instant::now() + Duration::from_secs(1);
            let Some(device) = self.find_port() else { return };
            match (self.open)(&device) {
                Ok(p) => {
                    let mut slot = self.slot.lock().unwrap();
                    if slot.stopped {
                        return;
                    }
                    slot.port = Some(p);
                }
                Err(e) => {
                    let denied = e.kind() == io::ErrorKind::PermissionDenied
                        || e.to_string().contains("Permission denied");
                    let (detail, fix) = if denied && cfg!(target_os = "linux") {
                        (format!("no permission to open {device}"),
                         "Fix: sudo usermod -aG dialout $USER, then log out and back in.")
                    } else if e.to_string().to_lowercase().contains("busy") {
                        (format!("{device} is busy: another program (another bridge?) has it"), "")
                    } else {
                        (format!("can't open {device}: {e}"), "")
                    };
                    if detail != self.last_error {
                        self.last_error = detail.clone();
                        self.emit(Event::Calc(CalcState::Off, detail));
                        if !fix.is_empty() {
                            self.log(fix);
                        }
                    }
                    return;
                }
            }
            self.last_error.clear();
            self.greeted = false;
            self.buf.clear();
            self.last_ask = Instant::now() - Duration::from_secs(1);
            self.emit(Event::Calc(CalcState::Linked, device.clone()));
            self.log(format!("Calculator linked on {device}."));
            return;
        }
        // until the calculator says hello, ask it to (its own hello is often
        // sent before the port opens, and lost)
        if !self.greeted && self.last_ask.elapsed() >= Duration::from_millis(500) {
            self.calc_write("\nR"); // the newline ends any half line left on it
            self.last_ask = Instant::now();
        }
        let mut data = [0u8; 4096];
        let got = match self.slot.lock().unwrap().port.as_mut() {
            Some(p) => p.poll_read(&mut data),
            None => return,
        };
        match got {
            Ok(n) => self.buf.extend_from_slice(&data[..n]),
            Err(e) if e.kind() == io::ErrorKind::TimedOut => {}
            Err(_) => return self.serial_close(Some("Calculator unplugged.")),
        }
        while let Some(end) = self.buf.iter().position(|&b| b == b'\n') {
            let raw: Vec<u8> = self.buf.drain(..=end).collect();
            let line = String::from_utf8_lossy(&raw[..end]).trim_end_matches('\r').to_string();
            self.calc_line(&line);
        }
        if self.buf.len() > 1000 {
            self.buf.clear();
        }
    }

    fn calc_line(&mut self, line: &str) {
        let Some((kind, body)) = line.split_once(' ') else { return };
        if kind == "H" {
            let mut n = calc_nick(body);
            if n.is_empty() {
                n = ascii_clean(&body.replace(' ', ""), WHO_MAX);
            }
            if n.is_empty() {
                return;
            }
            let first = self.nick.is_empty();
            self.greeted = true;
            self.nick = n.clone();
            self.emit(Event::Calc(CalcState::Ok, n.clone()));
            self.log(format!("[calc] hello from {n}"));
            // SAXCE may have just been reopened: tell it where things stand
            if let Some(to) = &self.joined {
                let line = format!("S Connected: {}", ascii_clean(to, TEXT_MAX));
                self.calc_write(&line);
            }
            if self.cfg.str("last_nick") != n {
                // only this key: what the window saved since starting stays
                self.cfg.set("last_nick", n.clone());
                let mut saved = Config::load();
                saved.set("last_nick", n.clone());
                saved.save();
            }
            if self.xmpp.is_some() || self.cfg.str("network") != "irc" {
                // SAX uses the account's name, not the calculator's
            } else if self.irc.is_none() {
                self.irc_start(n);
            } else if !(first && n == self.early_nick) {
                if let Some(i) = self.irc.as_mut() {
                    i.set_nick(&n);
                }
            }
        } else if kind == "M" {
            let text = ascii_clean(body, TEXT_MAX).trim().to_string();
            if text.is_empty() {
                return;
            }
            self.log(format!("[calc] says: {text}"));
            if let Some(x) = self.xmpp.as_mut() {
                x.say(text);
            } else if let Some(i) = self.irc.as_mut() {
                i.say(text);
            } else {
                self.status("Not connected yet; message not sent.");
            }
        }
    }

    fn pc_say(&mut self, raw: &str) {
        let text = ascii_clean(raw.replace(['\r', '\n'], " ").trim(), TEXT_MAX);
        if text.is_empty() {
            return;
        }
        if let Some(x) = self.xmpp.as_mut() {
            let who = ascii_clean(&x.nick, WHO_MAX);
            x.say(text.clone());
            self.calc_write(&format!("M {who}\t{text}"));
        } else if self.nick.is_empty() {
            self.log("The calculator hasn't connected yet; nothing to send as.");
        } else {
            let line = format!("M {}\t{text}", self.nick);
            self.calc_write(&line);
            if let Some(i) = self.irc.as_mut() {
                i.say(text);
            }
        }
    }

    fn irc_start(&mut self, nick: String) {
        let mut irc = Irc::new(self.cfg.str("server"), self.cfg.irc_port(), self.cfg.tls(),
                               self.cfg.str("channel"), nick);
        irc.connect();
        self.irc = Some(irc);
        self.forward();
    }

    fn xmpp_start(&mut self, typed: String, fetch: &mut FetchParams) {
        let mut jid = self.cfg.str("jid").trim().to_string();
        if !jid.is_empty() && !jid.contains('@') {
            jid += "@cemetech.net";
        }
        if jid.is_empty() || typed.is_empty() {
            self.emit(Event::Net(NetState::Down, "no account".into()));
            self.status("Type your Cemetech username and password.");
            self.emit(Event::Failed);
            return;
        }
        // use the credentials the website hands out, pasted into "sax_params" or
        // fetched; failing that, try the password as typed
        let mut params = self.cfg.0["sax_params"].clone();
        if params["jid"].as_str().unwrap_or_default().is_empty() {
            let user = jid.split('@').next().unwrap_or("").to_string();
            params = fetch(&user, &typed).unwrap_or_else(|e| {
                self.log(format!("Couldn't get SAX's connection parameters ({e}); trying the password as typed."));
                Value::Null
            });
        }
        let pick = |key: &str| params[key].as_str().filter(|s| !s.is_empty()).map(String::from);
        let or = |own: String, key: &str| if own.is_empty() { pick(key).unwrap_or_default() } else { own };
        let jid = pick("jid").unwrap_or(jid);
        let password = pick("password").unwrap_or(typed);
        let room = or(self.cfg.str("room"), "room");
        let chat_name = or(self.cfg.str("chat_name"), "nickname");
        let list = |v: &Value| -> Vec<String> {
            v.as_array().into_iter().flatten().filter_map(|j| j.as_str().map(String::from)).collect()
        };
        let mut bridge_jids = list(&params["bridgeJids"]);
        if bridge_jids.is_empty() {
            bridge_jids = list(&self.cfg.0["bridge_jids"]);
        }
        let mut url = pick("ws").unwrap_or_else(|| self.cfg.str("xmpp_url"));
        if url.is_empty() {
            url = Config::default().str("xmpp_url");
        }
        if url.starts_with('/') {
            url = format!("wss://www.cemetech.net{url}");
        }
        let mut xmpp = Xmpp::new(url, &jid, password, room, chat_name, bridge_jids);
        xmpp.connect();
        self.xmpp = Some(xmpp);
        self.forward();
    }
}
