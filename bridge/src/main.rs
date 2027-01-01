//! SAX-CE bridge: chat on Cemetech SAX from a TI-84 Plus CE over USB.
//!
//!   saxce-bridge                         the window
//!   saxce-bridge --cli --jid yourname    in a terminal (asks for the password)
//!   saxce-bridge --cli --network irc [--server S] [--irc-port N] [--tls] [--channel C]
//!   also: --port DEVICE, --room NAME

mod bridge;
mod config;
mod gui;
mod irc;
mod net;
mod serial;
mod text;
mod web;
mod xmpp;

#[cfg(test)]
mod tests;

use config::Config;
use net::Event;
use std::io::{BufRead, Write};

const USAGE: &str = "saxce-bridge                  open the window
saxce-bridge --cli [options]  run in the terminal
  --network xmpp|irc  --jid NAME  --room NAME  --port DEVICE
  --server HOST  --irc-port N  --tls  --channel NAME";

fn read_password(who: &str) -> String {
    eprint!("Password for {who}: ");
    let _ = std::io::stderr().flush();
    let echo = |on: &str| std::process::Command::new("stty").arg(on).status();
    let hidden = echo("-echo").is_ok_and(|s| s.success());
    let mut line = String::new();
    let _ = std::io::stdin().lock().read_line(&mut line);
    if hidden {
        let _ = echo("echo");
        eprintln!();
    }
    line.trim_end_matches(['\r', '\n']).to_string()
}

fn cli(args: &[String]) -> Result<(), String> {
    let mut cfg = Config::load();
    let mut it = args.iter();
    while let Some(arg) = it.next() {
        let mut value = || it.next().cloned().ok_or(format!("{arg} needs a value"));
        match arg.as_str() {
            "--cli" => {}
            "--tls" => cfg.set("tls", true),
            "--port" | "--network" | "--jid" | "--room" | "--server" | "--channel" => {
                cfg.set(&arg[2..], value()?)
            }
            "--irc-port" => {
                let n: u16 = value()?.parse().map_err(|_| "--irc-port needs a number".to_string())?;
                cfg.set("irc_port", n)
            }
            _ => return Err(format!("unknown option {arg}\n{USAGE}")),
        }
    }
    cfg.save();
    let password = if cfg.str("network") != "irc" { read_password(&cfg.str("jid")) } else { String::new() };
    let handle = bridge::start(cfg, password, Box::new(move |e| match e {
        Event::Chat { who, text, .. } => println!("<{who}> {text}"),
        Event::Log(s) | Event::Status(s) => println!("{s}"),
        Event::Failed => std::process::exit(1),
        Event::Net(state, detail) => println!("[net] {state:?} {detail}"),
        Event::Calc(state, detail) => println!("[calc] {state:?} {detail}"),
    }));
    println!("Type a message and press Enter to send it as the calculator's user; Ctrl+C quits.");
    for line in std::io::stdin().lock().lines().map_while(Result::ok) {
        handle.send(bridge::Command::Say(line));
    }
    Ok(())
}

/// Just added to dialout (the calculator's port) but not logged in again
/// since: run again with the group.
#[cfg(target_os = "linux")]
fn join_dialout() {
    use std::os::unix::process::CommandExt;
    use std::process::Command;
    let has = |args: &[&str]| {
        Command::new("id").args(args).output().is_ok_and(|o| {
            String::from_utf8_lossy(&o.stdout).split_whitespace().any(|g| g == "dialout")
        })
    };
    let Ok(user) = std::env::var("USER") else { return };
    if std::env::var_os("SAXCE_SG").is_some() || has(&["-nG"]) || !has(&["-nG", &user]) {
        return;
    }
    let Ok(exe) = std::env::current_exe() else { return };
    let quoted = format!("exec '{}'", exe.display().to_string().replace('\'', r"'\''"));
    // returns only if sg couldn't be run
    let _ = Command::new("sg").args(["dialout", "-c", &quoted]).env("SAXCE_SG", "1").exec();
}

fn main() {
    net::init_tls();
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.iter().any(|a| a == "--help" || a == "-h") {
        println!("{USAGE}");
    } else if !args.is_empty() {
        if let Err(e) = cli(&args) {
            eprintln!("{e}");
            std::process::exit(2);
        }
    } else {
        #[cfg(target_os = "linux")]
        join_dialout();
        if let Err(e) = gui::run() {
            eprintln!("Couldn't open the window ({e}). Use --cli for the terminal version.");
            std::process::exit(1);
        }
    }
}
