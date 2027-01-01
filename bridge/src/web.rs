//! Sign in to the Cemetech website and fetch SAX's connection parameters
//! (the web client's /_sax/connection_params): the website hands out the XMPP
//! JID and a server password; the forum password itself is only for the website.

use serde_json::Value;
use std::time::Duration;

const SITE: &str = "https://www.cemetech.net";

pub fn connection_params(user: &str, password: &str) -> Result<Value, String> {
    let agent: ureq::Agent = ureq::Agent::config_builder()
        .timeout_global(Some(Duration::from_secs(20)))
        .max_redirects(0) // look at each answer ourselves
        .max_redirects_will_error(false)
        .http_status_as_error(false)
        .user_agent(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 \
             (KHTML, like Gecko) Chrome/130.0 Safari/537.36",
        )
        .build()
        .into();
    let reach = |e: ureq::Error| format!("can't reach cemetech.net ({e})");
    let login = format!("{SITE}/forum/login.php");
    agent.get(&login).call().map_err(reach)?; // the session cookie phpBB wants before a POST
    let form = [("username", user), ("password", password), ("login", "Login"),
                ("autologin", ""), ("redirect", "")];
    let code = agent.post(&login).send_form(form).map_err(reach)?.status().as_u16();
    if code >= 400 {
        return Err(format!("the website's sign-in page answered {code}"));
    }
    let mut answer = agent.get(format!("{SITE}/_sax/connection_params")).call().map_err(reach)?;
    let code = answer.status().as_u16();
    if (300..400).contains(&code) {
        return Err("the website didn't sign you in (check the username and password)".into());
    }
    if code != 200 {
        return Err(format!("{SITE}/_sax/connection_params answered {code}"));
    }
    let body = answer.body_mut().read_to_string().map_err(reach)?;
    let params: Value = serde_json::from_str(&body)
        .map_err(|_| "the website didn't sign you in (check the account and password)".to_string())?;
    if params["jid"].as_str().unwrap_or_default().is_empty() {
        return Err("the server didn't hand out connection parameters".into());
    }
    Ok(params)
}
