//! SAX over XMPP (WebSocket, RFC 7395), doing what Cemetech's web client does.

use crate::net::{self, Backoff, Event, NetState};
use base64::{engine::general_purpose::STANDARD as B64, Engine};
use roxmltree::{Document, Node};
use std::io;
use std::net::TcpStream;
use std::time::{Duration, Instant};
use tungstenite::{client::IntoClientRequest, Message, WebSocket, stream::MaybeTlsStream};

const NS_FRAMING: &str = "urn:ietf:params:xml:ns:xmpp-framing";
const NS_SASL: &str = "urn:ietf:params:xml:ns:xmpp-sasl";
const NS_BIND: &str = "urn:ietf:params:xml:ns:xmpp-bind";
const NS_SESSION: &str = "urn:ietf:params:xml:ns:xmpp-session";
const NS_ITEMS: &str = "http://jabber.org/protocol/disco#items";
const NS_MUC: &str = "http://jabber.org/protocol/muc";
const SAX_ROOM: &str = "sax-ng@conference.cemetech.net"; // the room Cemetech's widget joins
const HISTORY: u32 = 30;
const PING_EVERY: Duration = Duration::from_secs(60);
const SILENCE_LIMIT: Duration = Duration::from_secs(150);
const SAX_MAX_MESSAGE: usize = 384; // the web client refuses this many or more
const MAX_PENDING: usize = 20;

type Socket = WebSocket<MaybeTlsStream<TcpStream>>;

#[derive(PartialEq)]
enum Phase {
    Open,
    Auth,
    Restart,
    Bind,
    Online,
}

pub struct Xmpp {
    url: String,
    node: String,
    domain: String,
    password: String,
    want_room: String,
    want_nick: String,
    bridge_jids: Vec<String>,
    ws: Option<Socket>,
    phase: Phase,
    server_name: String,
    room: String,
    pub nick: String,
    nick_tries: u32,
    joined: bool,
    gave_up: bool,
    why: String,
    seq: u64,
    iqs: Vec<(String, &'static str)>,
    sent_ids: Vec<String>,
    pending: Vec<String>,
    last_rx: Instant,
    last_ping: Instant,
    last_flush: Instant,
    backoff: Backoff,
    out: Vec<Event>,
}

/// Escaped, keeping only characters XML can carry.
fn esc(s: &str) -> String {
    let mut out = String::new();
    for c in s.chars() {
        match c {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '"' => out.push_str("&quot;"),
            '\t' | '\n' | '\r' => out.push(c),
            c if c < ' ' || c == '\u{fffe}' || c == '\u{ffff}' => {}
            c => out.push(c),
        }
    }
    out
}

/// A random (version 4) UUID, the kind of message id the web client uses.
fn uuid() -> String {
    let mut b = [0u8; 16];
    let _ = getrandom::fill(&mut b);
    b[6] = (b[6] & 0x0f) | 0x40;
    b[8] = (b[8] & 0x3f) | 0x80;
    let hex: String = b.iter().map(|x| format!("{x:02x}")).collect();
    format!("{}-{}-{}-{}-{}", &hex[..8], &hex[8..12], &hex[12..16], &hex[16..20], &hex[20..])
}

/// The entities the web client decodes in message bodies (a second time).
fn decode_entities(s: &str) -> String {
    const ENTITIES: [(&str, char); 10] = [
        ("&amp;", '&'), ("&#38;", '&'), ("&lt;", '<'), ("&#60;", '<'), ("&gt;", '>'),
        ("&#62;", '>'), ("&apos;", '\''), ("&#39;", '\''), ("&quot;", '"'), ("&#34;", '"'),
    ];
    let mut out = String::new();
    let mut rest = s;
    while let Some(i) = rest.find('&') {
        out.push_str(&rest[..i]);
        rest = &rest[i..];
        match ENTITIES.iter().find(|(e, _)| rest.starts_with(e)) {
            Some((e, c)) => {
                out.push(*c);
                rest = &rest[e.len()..];
            }
            None => {
                out.push('&');
                rest = &rest[1..];
            }
        }
    }
    out + rest
}

fn child<'a, 'i>(el: Node<'a, 'i>, name: &str) -> Option<Node<'a, 'i>> {
    el.children().find(|c| c.is_element() && c.tag_name().name() == name)
}

/// The first child that isn't the human-readable <text>: the error condition.
fn condition(el: Node) -> String {
    el.children()
        .find(|c| c.is_element() && c.tag_name().name() != "text")
        .map_or("unknown error".into(), |c| c.tag_name().name().into())
}

/// "[Origin] [nick] the message" from a bridge shows as "[Origin] nick".
fn bridge_line(text: &str) -> Option<(String, String)> {
    let (origin, rest) = text.split_once("] [")?;
    if !origin.starts_with('[') || origin.chars().count() != 2 {
        return None;
    }
    let (nick, msg) = rest.split_once("] ")?;
    Some((format!("{origin}] {nick}"), msg.into()))
}

impl Xmpp {
    pub fn new(url: String, jid: &str, password: String, room: String, nick: String,
               bridge_jids: Vec<String>) -> Self {
        let (node, domain) = jid.trim().split_once('@').unwrap_or((jid.trim(), ""));
        let want_nick = if nick.trim().is_empty() { node.into() } else { nick.trim().into() };
        let now = Instant::now();
        Xmpp {
            url,
            node: node.into(),
            domain: if domain.is_empty() { "cemetech.net".into() } else { domain.into() },
            password,
            want_room: room.trim().into(),
            nick: String::new(),
            want_nick,
            bridge_jids,
            ws: None,
            phase: Phase::Open,
            server_name: String::new(),
            room: String::new(),
            nick_tries: 0,
            joined: false,
            gave_up: false,
            why: String::new(),
            seq: 0,
            iqs: Vec::new(),
            sent_ids: Vec::new(),
            pending: Vec::new(),
            last_rx: now,
            last_ping: now,
            last_flush: now - Duration::from_secs(1),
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

    fn open_socket(&self) -> Result<Socket, String> {
        let request = self.url.as_str().into_client_request().map_err(|e| e.to_string())?;
        let uri = request.uri().clone();
        let host = uri.host().unwrap_or_default().to_string();
        let secure = uri.scheme_str() == Some("wss");
        let port = uri.port_u16().unwrap_or(if secure { 443 } else { 80 });
        let sock = net::tcp(&host, port).map_err(|e| e.to_string())?;
        let mut request = request;
        request.headers_mut().insert("Sec-WebSocket-Protocol", "xmpp".parse().unwrap());
        let (ws, _) = tungstenite::client_tls(request, sock).map_err(|e| e.to_string())?;
        let tcp = match ws.get_ref() {
            MaybeTlsStream::Plain(s) => s,
            MaybeTlsStream::Rustls(s) => &s.sock,
            _ => return Err("unsupported connection".into()),
        };
        tcp.set_read_timeout(Some(Duration::from_millis(50))).map_err(|e| e.to_string())?;
        Ok(ws)
    }

    pub fn connect(&mut self) {
        self.phase = Phase::Open;
        self.joined = false;
        self.room.clear();
        self.nick = self.want_nick.clone();
        self.nick_tries = 0;
        self.iqs.clear();
        self.why.clear();
        self.backoff.started();
        self.last_rx = Instant::now();
        self.last_ping = Instant::now();
        self.server_name = self.domain.clone();

        let (scheme, rest) = self.url.split_once("://").unwrap_or(("", ""));
        let host = rest.split(['/', ':']).next().unwrap_or("").to_string();
        let local = host == "localhost" || host == "127.0.0.1";
        if !(scheme == "wss" || (scheme == "ws" && local)) {
            return self.fail("the server address must start with wss://, so the password is sent encrypted".into());
        }
        self.net(NetState::Connecting, host.clone());
        self.status(format!("Connecting to {host}..."));
        match self.open_socket() {
            Ok(ws) => {
                self.ws = Some(ws);
                self.send_open();
            }
            Err(e) => self.dropped(&e),
        }
    }

    fn send_open(&mut self) {
        let x = format!(r#"<open xmlns="{NS_FRAMING}" to="{}" version="1.0"/>"#, esc(&self.domain));
        self.raw(x);
    }

    fn raw(&mut self, xml: String) {
        let Some(ws) = self.ws.as_mut() else { return };
        if let Err(e) = ws.send(Message::text(xml)) {
            self.dropped(&e.to_string());
        }
    }

    fn dropped(&mut self, why: &str) {
        self.ws = None;
        self.joined = false;
        if self.gave_up {
            return;
        }
        let d = self.backoff.next();
        self.net(NetState::Down, format!("{why}; retrying in {d}s"));
        self.status(format!("SAX: {why}. Retrying in {d}s."));
    }

    /// Give up: retrying wouldn't change anything.
    fn fail(&mut self, text: String) {
        self.stop();
        self.net(NetState::Down, text.clone());
        self.status(text);
        self.out.push(Event::Failed);
    }

    pub fn stop(&mut self) {
        if self.gave_up {
            return;
        }
        self.gave_up = true;
        if self.joined {
            let to = esc(&format!("{}/{}", self.room, self.nick));
            self.raw(format!(r#"<presence to="{to}" type="unavailable"/>"#));
        }
        self.raw(format!(r#"<close xmlns="{NS_FRAMING}"/>"#));
        if let Some(mut ws) = self.ws.take() {
            let _ = ws.close(None);
            let _ = ws.flush();
        }
        self.joined = false;
    }

    pub fn say(&mut self, text: String) {
        let text = text.replace(['\r', '\n'], " ");
        if text.chars().count() >= SAX_MAX_MESSAGE {
            self.status("Message not sent: too long (more than 384 characters).");
        } else if self.joined && self.pending.is_empty() {
            self.send_chat(text);
        } else if self.pending.len() >= MAX_PENDING {
            self.status("Queue full; message dropped.");
        } else {
            self.pending.push(text);
            self.status(format!("Queued; sends when joined ({} waiting).", self.pending.len()));
        }
    }

    fn next_id(&mut self) -> String {
        self.seq += 1;
        format!("sx{}", self.seq)
    }

    fn send_chat(&mut self, text: String) {
        let id = uuid();
        self.sent_ids.push(id.clone());
        if self.sent_ids.len() > 50 {
            self.sent_ids.remove(0);
        }
        let x = format!(r#"<message to="{}" type="groupchat" id="{id}"><body>{}</body><x xmlns="jabber:x:event"><composing/></x></message>"#,
                        esc(&self.room), esc(&text));
        self.raw(x);
        self.out.push(Event::Log(format!("[sax] sent to {} as {}", self.room, self.nick)));
        self.out.push(Event::Chat { who: self.nick.clone(), text, mine: true });
    }

    fn iq(&mut self, kind: &str, to: &str, payload: &str, purpose: &'static str) {
        let id = self.next_id();
        if !purpose.is_empty() {
            self.iqs.push((id.clone(), purpose));
        }
        let to = if to.is_empty() { String::new() } else { format!(r#" to="{}""#, esc(to)) };
        self.raw(format!(r#"<iq type="{kind}" id="{id}"{to}>{payload}</iq>"#));
    }

    /// Call often: reads the connection, keeps it alive, reconnects.
    pub fn step(&mut self) {
        let Some(ws) = self.ws.as_mut() else {
            if !self.gave_up && self.backoff.due() {
                self.connect();
            }
            std::thread::sleep(Duration::from_millis(50));
            return;
        };
        match ws.read() {
            Ok(Message::Text(text)) => {
                self.last_rx = Instant::now();
                if let Ok(doc) = Document::parse(&text) {
                    self.handle(doc.root_element());
                }
            }
            Ok(_) => self.last_rx = Instant::now(),
            Err(tungstenite::Error::Io(e))
                if matches!(e.kind(), io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut) => {}
            Err(e) => {
                let why = if self.why.is_empty() { e.to_string() } else { self.why.clone() };
                return self.dropped(&why);
            }
        }
        if self.ws.is_none() || self.phase != Phase::Online {
            return;
        }
        if self.joined && !self.pending.is_empty() && self.last_flush.elapsed() >= Duration::from_secs(1) {
            let text = self.pending.remove(0);
            self.send_chat(text);
            self.last_flush = Instant::now();
        }
        if self.last_rx.elapsed() > SILENCE_LIMIT {
            return self.dropped("the server stopped answering");
        }
        if self.last_ping.elapsed() >= PING_EVERY {
            self.last_ping = Instant::now();
            let to = self.server_name.clone();
            self.iq("get", &to, r#"<ping xmlns="urn:xmpp:ping"/>"#, "");
        }
    }

    fn handle(&mut self, el: Node) {
        match el.tag_name().name() {
            "open" => {
                if let Some(from) = el.attribute("from") {
                    self.server_name = from.into(); // the server's own name for itself
                }
            }
            "close" => self.dropped("the server closed the stream"),
            "features" if self.phase == Phase::Open => self.sign_in(el),
            "features" if self.phase == Phase::Restart => {
                self.phase = Phase::Bind;
                let mut id = [0u8; 3];
                let _ = getrandom::fill(&mut id);
                let res = format!("saxce-{:02x}{:02x}{:02x}", id[0], id[1], id[2]);
                self.iq("set", "", &format!(r#"<bind xmlns="{NS_BIND}"><resource>{res}</resource></bind>"#), "bind");
            }
            "success" => {
                self.phase = Phase::Restart;
                self.send_open();
            }
            "failure" => {
                let cond = condition(el);
                let reason = match cond.as_str() {
                    "not-authorized" => "wrong username or password",
                    "account-disabled" => "the account is disabled",
                    "credentials-expired" => "the password has expired",
                    "temporary-auth-failure" => "the server couldn't check the password; try again later",
                    other => other,
                };
                self.fail(format!("Sign-in failed: {reason}. Check the Cemetech username and password."));
            }
            "error" => {
                let text = child(el, "text").and_then(|t| t.text()).map(String::from);
                self.why = format!("server error ({})", text.unwrap_or_else(|| condition(el)));
            }
            "iq" => self.handle_iq(el),
            "presence" => self.handle_presence(el),
            "message" => self.handle_message(el),
            _ => {}
        }
    }

    fn sign_in(&mut self, features: Node) {
        let plain = child(features, "mechanisms")
            .is_some_and(|m| m.children().any(|c| c.text().map(str::trim) == Some("PLAIN")));
        if !plain {
            return self.fail("The server doesn't take password sign-in.".into());
        }
        self.phase = Phase::Auth;
        self.net(NetState::Connecting, "signing in");
        let token = B64.encode(format!("\0{}\0{}", self.node, self.password));
        self.raw(format!(r#"<auth xmlns="{NS_SASL}" mechanism="PLAIN">{token}</auth>"#));
    }

    fn handle_iq(&mut self, el: Node) {
        let kind = el.attribute("type").unwrap_or("");
        let id = el.attribute("id").unwrap_or("").to_string();
        let from = el.attribute("from").unwrap_or("").to_string();
        if kind == "get" && child(el, "ping").is_some() {
            let to = if from.is_empty() { self.server_name.clone() } else { from };
            return self.raw(format!(r#"<iq type="result" id="{}" to="{}"/>"#, esc(&id), esc(&to)));
        }
        if kind == "get" || kind == "set" {
            return self.raw(format!(
                r#"<iq type="error" id="{}" to="{}"><error type="cancel"><service-unavailable xmlns="urn:ietf:params:xml:ns:xmpp-stanzas"/></error></iq>"#,
                esc(&id), esc(&from)));
        }
        let Some(i) = self.iqs.iter().position(|(k, _)| *k == id) else { return };
        let purpose = self.iqs.remove(i).1;
        let items: Vec<String> = child(el, "query")
            .into_iter()
            .flat_map(|q| q.children())
            .filter_map(|c| c.attribute("jid").map(String::from))
            .collect();
        let query = format!(r#"<query xmlns="{NS_ITEMS}"/>"#);
        let local = |jid: &str| jid.split('@').next().unwrap_or("").to_string();
        match purpose {
            "bind" => {
                if kind != "result" {
                    return self.dropped("couldn't bind a session");
                }
                // older servers want a session; harmless otherwise
                self.iq("set", "", &format!(r#"<session xmlns="{NS_SESSION}"/>"#), "");
                self.raw("<presence/>".into());
                self.phase = Phase::Online;
                if self.want_room.is_empty() {
                    self.net(NetState::Connecting, "finding the SAX room");
                    let to = self.server_name.clone();
                    self.iq("get", &to, &query, "services");
                } else if self.want_room.contains('@') {
                    self.join(self.want_room.clone());
                } else {
                    self.join(format!("{}@conference.{}", self.want_room, self.server_name));
                }
            }
            "services" => {
                let service = items.iter().find(|j| {
                    j.starts_with("conference.") || j.split('.').next().unwrap_or("").contains("muc")
                });
                match service {
                    Some(s) => self.iq("get", s, &query, "rooms"),
                    None => self.join(SAX_ROOM.into()),
                }
            }
            "rooms" => {
                let pick = items.iter().find(|r| local(r) == "sax-ng")
                    .or_else(|| items.iter().find(|r| local(r).to_lowercase().contains("sax")))
                    .or_else(|| (items.len() == 1).then(|| &items[0]));
                match pick {
                    Some(r) => self.join(r.clone()),
                    None => {
                        let names: Vec<_> = items.iter().take(10).map(|r| local(r)).collect();
                        let listing = if names.is_empty() { "none".into() } else { names.join(", ") };
                        self.status(format!("No SAX room in the list ({listing}); trying {SAX_ROOM}."));
                        self.join(SAX_ROOM.into());
                    }
                }
            }
            _ => {}
        }
    }

    fn join(&mut self, room: String) {
        let short = room.split('@').next().unwrap_or("").to_string();
        self.room = room;
        self.net(NetState::Connecting, format!("joining {short}"));
        let to = esc(&format!("{}/{}", self.room, self.nick));
        self.raw(format!(r#"<presence to="{to}"><x xmlns="{NS_MUC}"><history maxstanzas="{HISTORY}"/></x></presence>"#));
    }

    fn handle_presence(&mut self, el: Node) {
        let from = el.attribute("from").unwrap_or("");
        let (room, who) = from.split_once('/').unwrap_or((from, ""));
        if !room.eq_ignore_ascii_case(&self.room) {
            return;
        }
        if el.attribute("type") == Some("error") {
            let cond = child(el, "error").map_or("error".into(), condition);
            if cond == "conflict" && self.nick_tries < 9 {
                self.nick_tries += 1;
                self.nick = format!("{}{}", self.want_nick, self.nick_tries);
                self.status(format!("The name {} is in use in the room; trying {}.", self.want_nick, self.nick));
                return self.join(self.room.clone());
            }
            let reason = match cond.as_str() {
                "conflict" => "that name is already in use",
                "not-authorized" => "it needs a password",
                "forbidden" => "you're banned from it",
                "item-not-found" => "there's no room by that name",
                "registration-required" => "it's members-only",
                "not-acceptable" => "the room won't take that name",
                other => other,
            };
            let short = room.split('@').next().unwrap_or("");
            return self.fail(format!("Can't join {short} as {}: {reason}.", self.nick));
        }
        // status 110 marks our own presence; it can be in any of several <x> elements
        let me = el.children()
            .filter(|c| c.tag_name().name() == "x")
            .any(|x| x.children().any(|s| s.attribute("code") == Some("110")));
        // failing that, our own name showing up (not leaving) means we're in
        if (me || (who == self.nick && el.attribute("type").is_none())) && !self.joined {
            self.joined = true;
            self.nick = who.into();
            self.net(NetState::Joined, format!("SAX as {who}"));
            self.status(format!("Joined SAX as {who}."));
        }
    }

    fn handle_message(&mut self, el: Node) {
        let kind = el.attribute("type");
        if kind != Some("groupchat") && kind != Some("error") {
            return;
        }
        let from = el.attribute("from").unwrap_or("");
        let (room, who) = from.split_once('/').unwrap_or((from, ""));
        if !room.eq_ignore_ascii_case(&self.room) {
            return;
        }
        // a refusal carries our own id back, so look for it before skipping echoes
        if let Some(err) = child(el, "error") {
            return self.status(format!("SAX refused a message: {}.", condition(err)));
        }
        if el.attribute("id").is_some_and(|id| self.sent_ids.iter().any(|s| s == id)) {
            // the room sending our own message back: proof that it arrived
            self.out.push(Event::Log("[sax] the room received it".into()));
            return;
        }
        let Some(body) = child(el, "body").and_then(|b| b.text()) else { return };
        if who.is_empty() {
            return;
        }
        // a bridge posting for someone else names them with XEP-0033 "ofrom"
        let sender = child(el, "addresses")
            .and_then(|a| a.children().find(|c| c.attribute("type") == Some("ofrom")))
            .and_then(|a| a.attribute("jid"))
            .unwrap_or(from);
        let sender = sender.split('/').next().unwrap_or("");
        let mut text = decode_entities(body);
        let mut who = who.to_string();
        if self.bridge_jids.iter().any(|j| j == sender) {
            if let Some((name, msg)) = bridge_line(&text) {
                who = name;
                text = msg;
            }
        }
        let mine = who == self.nick;
        self.out.push(Event::Chat { who, text, mine });
    }
}
