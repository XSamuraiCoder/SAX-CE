//! End to end, against a fake calculator and fake IRC and XMPP servers.

use crate::bridge::{self, Command, OpenPort};
use crate::config::Config;
use crate::net::{Event, NetState};
use crate::serial::Port;
use crate::text::*;
use serde_json::{json, Value};
use std::io::{self, BufRead, BufReader, Write};
use std::net::TcpListener;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

#[derive(Default)]
struct CalcData {
    to_bridge: Vec<u8>,
    written: Vec<String>,
    greeted: bool,
}

#[derive(Clone, Default)]
struct FakeCalc(Arc<Mutex<CalcData>>);

impl Port for FakeCalc {
    fn poll_read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        let mut d = self.0.lock().unwrap();
        let n = d.to_bridge.len().min(buf.len());
        buf[..n].copy_from_slice(&d.to_bridge[..n]);
        d.to_bridge.drain(..n);
        Ok(n)
    }

    fn send(&mut self, data: &[u8]) -> io::Result<()> {
        let mut d = self.0.lock().unwrap();
        for line in String::from_utf8_lossy(data).lines() {
            d.written.push(line.to_string());
            if line == "R" && !d.greeted {
                d.greeted = true;
                d.to_bridge.extend_from_slice(b"H akhil\nM queued before joining\n");
            }
        }
        Ok(())
    }
}

impl FakeCalc {
    fn has(&self, line: &str) -> bool {
        self.0.lock().unwrap().written.iter().any(|l| l == line)
    }

    fn opener(&self) -> OpenPort {
        let me = self.clone();
        Box::new(move |_| Ok(Box::new(me.clone()) as Box<dyn Port>))
    }
}

fn wait_for(what: &str, mut f: impl FnMut() -> bool) {
    let end = Instant::now() + Duration::from_secs(5);
    while !f() {
        assert!(Instant::now() < end, "timed out waiting for {what}");
        std::thread::sleep(Duration::from_millis(20));
    }
}

type Log<T> = Arc<Mutex<Vec<T>>>;

fn recorder() -> (Log<Event>, bridge::OnEvent) {
    let events: Log<Event> = Default::default();
    let e = events.clone();
    (events, Box::new(move |ev| e.lock().unwrap().push(ev)))
}

fn has<T: PartialEq<U>, U>(log: &Log<T>, want: U) -> bool {
    log.lock().unwrap().iter().any(|x| *x == want)
}

fn fake_irc() -> (u16, Log<String>) {
    let srv = TcpListener::bind("127.0.0.1:0").unwrap();
    let port = srv.local_addr().unwrap().port();
    let got: Log<String> = Default::default();
    let log = got.clone();
    std::thread::spawn(move || {
        let (mut conn, _) = srv.accept().unwrap();
        let mut lines = BufReader::new(conn.try_clone().unwrap()).lines();
        let (mut nick, mut user) = (String::new(), false);
        while let Some(Ok(line)) = lines.next() {
            log.lock().unwrap().push(line.clone());
            let (cmd, arg) = line.split_once(' ').unwrap_or((&line, ""));
            if cmd == "NICK" && arg == "akhil" {
                conn.write_all(b":srv 433 * akhil :Nickname is already in use\r\n").unwrap();
                continue;
            }
            if cmd == "NICK" {
                nick = arg.into();
            }
            user |= cmd == "USER";
            if (cmd == "NICK" || cmd == "USER") && user && !nick.is_empty() {
                write!(conn, ":srv 001 {nick} :Welcome\r\n").unwrap();
            }
            if cmd == "JOIN" {
                write!(conn, ":{nick}!u@h JOIN {arg}\r\nPING :keepalive\r\n").unwrap();
                write!(conn, ":saxjax!s@h PRIVMSG {arg} :(SAX) [Kerm] \x02hello\x02 calc\r\n").unwrap();
            }
        }
    });
    (port, got)
}

#[test]
fn calculator_to_irc_and_back() {
    let (port, got) = fake_irc();
    let calc = FakeCalc::default();
    let (events, on_event) = recorder();
    let mut cfg = Config::default();
    for (k, v) in [("network", json!("irc")), ("server", json!("127.0.0.1")), ("irc_port", json!(port)),
                   ("port", json!("FAKE"))] {
        cfg.set(k, v);
    }
    let bridge = bridge::start_with(cfg, String::new(), on_event, calc.opener(),
                                    Box::new(|_, _| Err("unused".into())));
    wait_for("join", || has(&events, Event::Net(NetState::Joined, "#cemetech as akhil1".into())));
    assert!(calc.has("R"));
    assert!(has(&got, "NICK akhil1"));
    wait_for("pong", || has(&got, "PONG :keepalive"));
    // SAXCE reopened: its hello is answered with the current state
    calc.0.lock().unwrap().to_bridge.extend_from_slice(b"H akhil\n");
    wait_for("refresh", || calc.has("S Connected: #cemetech as akhil1"));
    wait_for("relayed line", || calc.has("M Kerm\thello calc"));
    wait_for("queued message", || has(&got, "PRIVMSG #cemetech :queued before joining"));
    bridge.send(Command::Say("from the pc\r\nQUIT :sneaky".into()));
    wait_for("pc message", || {
        got.lock().unwrap().iter().any(|l| l.starts_with("PRIVMSG #cemetech :from the pc"))
    });
    assert!(!has(&got, "QUIT :sneaky"), "one message, one IRC line");
    assert!(calc.has("M akhil\tfrom the pc  QUIT :sneaky"));
}

/// Takes one PLAIN sign-in, lists a SAX room, makes the first nick conflict, then relays.
fn fake_xmpp() -> (u16, Log<String>) {
    let srv = TcpListener::bind("127.0.0.1:0").unwrap();
    let port = srv.local_addr().unwrap().port();
    let got: Log<String> = Default::default();
    let log = got.clone();
    std::thread::spawn(move || {
        use tungstenite::handshake::server::{Request, Response};
        let (conn, _) = srv.accept().unwrap();
        #[allow(clippy::result_large_err)]
        let callback = |_: &Request, mut r: Response| {
            r.headers_mut().insert("Sec-WebSocket-Protocol", "xmpp".parse().unwrap());
            Ok(r)
        };
        let mut ws = tungstenite::accept_hdr(conn, callback).unwrap();
        let room = "sax-ng@conference.xmpp.example";
        let items = "http://jabber.org/protocol/disco#items";
        let sasl = "urn:ietf:params:xml:ns:xmpp-sasl";
        let mut opens = 0;
        while let Ok(msg) = ws.read() {
            let Ok(st) = msg.into_text() else { break };
            let st = st.to_string();
            log.lock().unwrap().push(st.clone());
            let doc = roxmltree::Document::parse(&st).unwrap();
            let el = doc.root_element();
            let id = el.attribute("id").unwrap_or("");
            let mut out = Vec::new();
            match el.tag_name().name() {
                "open" => {
                    opens += 1;
                    out.push(r#"<open xmlns="urn:ietf:params:xml:ns:xmpp-framing" from="xmpp.example" id="s" version="1.0"/>"#.into());
                    out.push(if opens == 1 {
                        format!(r#"<features xmlns="http://etherx.jabber.org/streams"><mechanisms xmlns="{sasl}"><mechanism>PLAIN</mechanism></mechanisms></features>"#)
                    } else {
                        r#"<features xmlns="http://etherx.jabber.org/streams"/>"#.to_string()
                    });
                }
                "auth" => {
                    use base64::{engine::general_purpose::STANDARD, Engine};
                    let ok = STANDARD.decode(el.text().unwrap()).unwrap() == b"\0akhil\0hunter2";
                    out.push(if ok { format!(r#"<success xmlns="{sasl}"/>"#) }
                             else { format!(r#"<failure xmlns="{sasl}"><not-authorized/></failure>"#) });
                }
                "iq" if st.contains("xmpp-bind") => out.push(format!(r#"<iq type="result" id="{id}"/>"#)),
                "iq" if st.contains("disco#items") => {
                    let list = if el.attribute("to") == Some("xmpp.example") {
                        r#"<item jid="pubsub.xmpp.example"/><item jid="conference.xmpp.example"/>"#.to_string()
                    } else {
                        format!(r#"<item jid="lobby@conference.xmpp.example"/><item jid="{room}"/>"#)
                    };
                    out.push(format!(r#"<iq type="result" id="{id}"><query xmlns="{items}">{list}</query></iq>"#));
                }
                "presence" if el.attribute("to") == Some(&format!("{room}/Akhil")) => {
                    out.push(format!(r#"<presence from="{room}/Akhil" type="error"><error type="cancel"><conflict/></error></presence>"#));
                }
                "presence" if el.attribute("to") == Some(&format!("{room}/Akhil1")) && el.attribute("type").is_none() => {
                    out.push(format!(r#"<presence from="{room}/Akhil1"><x xmlns="vcard-temp:x:update"/><x xmlns="http://jabber.org/protocol/muc#user"><status code="110"/></x></presence>"#));
                    out.push(format!(r#"<message from="{room}/Kerm" type="groupchat"><body>hello &amp; welcome</body></message>"#));
                    out.push(r#"<iq type="get" id="p1" from="xmpp.example"><ping xmlns="urn:xmpp:ping"/></iq>"#.into());
                }
                "message" if st.contains("nope") => out.push(format!(r#"<message from="{room}" type="error" id="{id}"><error type="auth"><forbidden/></error></message>"#)),
                "message" => out.push(st.replacen(&format!(r#"to="{room}""#), &format!(r#"from="{room}/Akhil1""#), 1)),
                _ => {}
            }
            for o in out {
                let _ = ws.send(tungstenite::Message::text(o));
            }
        }
    });
    (port, got)
}

#[test]
fn calculator_to_sax_over_xmpp() {
    crate::net::init_tls();
    let (port, got) = fake_xmpp();
    let calc = FakeCalc::default();
    let (events, on_event) = recorder();
    let mut cfg = Config::default();
    cfg.set("jid", "Akhil");
    cfg.set("port", "FAKE");
    let asked: Log<(String, String)> = Default::default();
    let a = asked.clone();
    // what the website's /_sax/connection_params hands out
    let fetch = Box::new(move |user: &str, password: &str| -> Result<Value, String> {
        a.lock().unwrap().push((user.into(), password.into()));
        Ok(json!({"jid": "akhil@xmpp.example", "password": "hunter2", "nickname": "Akhil",
                  "ws": format!("ws://127.0.0.1:{port}/ws"), "bridgeJids": []}))
    });
    let bridge = bridge::start_with(cfg, "forum-password".into(), on_event, calc.opener(), fetch);
    let sent = |part: &str| got.lock().unwrap().iter().any(|g| g.contains(part));
    wait_for("join", || has(&events, Event::Net(NetState::Joined, "SAX as Akhil1".into())));
    wait_for("room message", || calc.has("M Kerm\thello & welcome"));
    wait_for("ping answer", || sent(r#"<iq type="result" id="p1""#));
    wait_for("queued calc message", || sent("queued before joining"));
    bridge.send(Command::Say("a <b> & c".into()));
    wait_for("pc message", || sent("<body>a &lt;b&gt; &amp; c</body>"));
    bridge.send(Command::Say("nope".into()));
    wait_for("refusal", || has(&events, Event::Status("SAX refused a message: forbidden.".into())));
    std::thread::sleep(Duration::from_millis(300));
    let mine: Vec<String> = events.lock().unwrap().iter().filter_map(|e| match e {
        Event::Chat { text, mine: true, .. } => Some(text.clone()),
        _ => None,
    }).collect();
    assert_eq!(mine, ["queued before joining", "a <b> & c", "nope"], "echoes not doubled");
    assert_eq!(*asked.lock().unwrap(), [("Akhil".to_string(), "forum-password".to_string())]);
    drop(bridge);
    wait_for("stream close", || sent("<close"));
}

#[test]
fn helpers() {
    assert_eq!(calc_nick("xsamuraicalc"), "xsamurai");
    assert_eq!(irc_nick("xsamuraicalc", 2), "xsamurai2");
    assert_eq!(unwrap_relay("saxjax", "(SAX) <Kerm> hi"), ("Kerm".into(), "hi".into()));
    assert_eq!(strip_formatting("\x0304,01red\x03 \x02bold\x02"), "red bold");
    assert_eq!(ascii_clean("héllo\tx", 10), "h?llo x");
}

#[test]
fn stop_releases_the_port_even_when_stuck() {
    let (port, _got) = fake_irc();
    let calc = FakeCalc::default();
    let mut cfg = Config::default();
    for (k, v) in [("network", json!("irc")), ("server", json!("127.0.0.1")), ("irc_port", json!(port)),
                   ("port", json!("FAKE"))] {
        cfg.set(k, v);
    }
    // the bridge thread hangs on the calculator's hello, as it would in a slow connect
    let stuck: bridge::OnEvent = Box::new(|e| {
        if matches!(e, Event::Log(s) if s.contains("hello from")) {
            std::thread::sleep(Duration::from_secs(20));
        }
    });
    let opened = Arc::new(());
    let (me, token) = (calc.clone(), opened.clone());
    struct Held(FakeCalc, #[allow(dead_code)] Arc<()>);
    impl Port for Held {
        fn poll_read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
            self.0.poll_read(buf)
        }
        fn send(&mut self, data: &[u8]) -> io::Result<()> {
            self.0.send(data)
        }
    }
    let open: OpenPort = Box::new(move |_| Ok(Box::new(Held(me.clone(), token.clone())) as Box<dyn Port>));
    let bridge = bridge::start_with(cfg, String::new(), stuck, open, Box::new(|_, _| Err("unused".into())));
    wait_for("open", || Arc::strong_count(&opened) == 3);
    std::thread::sleep(Duration::from_millis(300));
    drop(bridge);
    assert_eq!(Arc::strong_count(&opened), 2, "the port is still held");
}
