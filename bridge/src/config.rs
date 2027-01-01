//! Settings, in the same file and format as the Python bridge. The password is never saved.

use serde_json::{json, Value};
use std::path::PathBuf;

#[derive(Clone, Debug, PartialEq)]
pub struct Config(pub Value);

fn defaults() -> Value {
    json!({"network": "xmpp", "jid": "", "xmpp_url": "wss://xmpp.cemetech.net/ws", "room": "",
           "chat_name": "", "server": "irc.efnet.org", "irc_port": 6667, "tls": false,
           "channel": "#cemetech", "port": "", "last_nick": "", "extra_usb_ids": [],
           "bridge_jids": [], "sax_params": {}})
}

fn path() -> Option<PathBuf> {
    let base = std::env::var_os("APPDATA")
        .map(PathBuf::from)
        .or_else(|| std::env::var_os("HOME").map(|h| PathBuf::from(h).join(".config")))?;
    Some(base.join("SAX-CE").join("bridge.json"))
}

impl Default for Config {
    fn default() -> Self {
        Config(defaults())
    }
}

impl Config {
    pub fn load() -> Self {
        let mut cfg = Config::default();
        let saved = path()
            .and_then(|p| std::fs::read_to_string(p).ok())
            .and_then(|s| serde_json::from_str::<Value>(&s).ok());
        if let Some(Value::Object(saved)) = saved {
            for (k, v) in saved {
                if cfg.0.get(&k).is_some() {
                    cfg.0[&k] = v;
                }
            }
        }
        cfg
    }

    pub fn save(&self) {
        if cfg!(test) {
            return; // keep the real settings file out of the tests
        }
        if let Some(p) = path() {
            let _ = p.parent().map(std::fs::create_dir_all);
            let _ = std::fs::write(p, serde_json::to_string_pretty(&self.0).unwrap_or_default());
        }
    }

    pub fn str(&self, key: &str) -> String {
        self.0[key].as_str().unwrap_or_default().to_string()
    }

    pub fn set(&mut self, key: &str, value: impl Into<Value>) {
        self.0[key] = value.into();
    }

    pub fn irc_port(&self) -> u16 {
        self.0["irc_port"].as_u64().and_then(|n| u16::try_from(n).ok()).unwrap_or(6667)
    }

    pub fn tls(&self) -> bool {
        self.0["tls"].as_bool().unwrap_or(false)
    }
}
