//! What the two chat connections share.

use rustls::pki_types::ServerName;
use std::io::{self, Read, Write};
use std::net::{TcpStream, ToSocketAddrs};
use std::sync::Arc;
use std::time::{Duration, Instant};

/// Which TLS implementation rustls uses, for the WebSocket and IRC.
#[allow(deprecated)] // ring's lack of post-quantum key exchange doesn't matter to a chat relay
pub fn init_tls() {
    let _ = rustls::crypto::ring::default_provider().install_default();
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum NetState {
    Off,
    Connecting,
    Joined,
    Down,
}

#[derive(Clone, Debug, PartialEq)]
pub enum CalcState {
    Off,
    Linked,
    Ok,
}

#[derive(Clone, Debug, PartialEq)]
pub enum Event {
    Log(String),
    Status(String),
    Chat { who: String, text: String, mine: bool },
    Calc(CalcState, String),
    Net(NetState, String),
    /// The connection gave up for good (wrong password, no room).
    Failed,
}

/// Retries after 5 s, doubling to 60 s; a session that lasted starts over.
pub struct Backoff {
    delay: u64,
    start: Instant,
    again: Option<Instant>,
}

impl Backoff {
    pub fn new() -> Self {
        Backoff { delay: 5, start: Instant::now(), again: None }
    }

    pub fn started(&mut self) {
        self.start = Instant::now();
        self.again = None;
    }

    pub fn next(&mut self) -> u64 {
        if self.start.elapsed() > Duration::from_secs(120) {
            self.delay = 5;
        }
        let d = self.delay;
        self.delay = (d * 2).min(60);
        self.again = Some(Instant::now() + Duration::from_secs(d));
        d
    }

    pub fn due(&self) -> bool {
        self.again.is_some_and(|t| Instant::now() >= t)
    }
}

pub trait Stream: Read + Write + Send {}
impl<T: Read + Write + Send> Stream for T {}

pub fn tcp(host: &str, port: u16) -> io::Result<TcpStream> {
    let mut last = io::Error::other("no address for that server");
    for addr in (host, port).to_socket_addrs()? {
        match TcpStream::connect_timeout(&addr, Duration::from_secs(20)) {
            Ok(s) => {
                s.set_read_timeout(Some(Duration::from_secs(20)))?;
                s.set_write_timeout(Some(Duration::from_secs(20)))?;
                return Ok(s);
            }
            Err(e) => last = e,
        }
    }
    Err(last)
}

/// A connection whose reads return after 50 ms if there's nothing.
pub fn connect(host: &str, port: u16, tls: bool) -> io::Result<Box<dyn Stream>> {
    let sock = tcp(host, port)?;
    let short = Some(Duration::from_millis(50));
    if !tls {
        sock.set_read_timeout(short)?;
        return Ok(Box::new(sock));
    }
    let roots = rustls::RootCertStore { roots: webpki_roots::TLS_SERVER_ROOTS.to_vec() };
    let config = rustls::ClientConfig::builder_with_provider(
        rustls::crypto::CryptoProvider::get_default().ok_or_else(|| io::Error::other("no TLS"))?.clone(),
    )
    .with_safe_default_protocol_versions()
    .map_err(io::Error::other)?
    .with_root_certificates(roots)
    .with_no_client_auth();
    let name = ServerName::try_from(host.to_string()).map_err(io::Error::other)?;
    let mut conn = rustls::ClientConnection::new(Arc::new(config), name).map_err(io::Error::other)?;
    let mut sock = sock;
    while conn.is_handshaking() {
        conn.complete_io(&mut sock)?;
    }
    sock.set_read_timeout(short)?;
    Ok(Box::new(rustls::StreamOwned::new(conn, sock)))
}
