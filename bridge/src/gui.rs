//! The window: the calculator, the chat connection, and a status bar.

use crate::bridge::{self, Command};
use crate::config::Config;
use crate::net::{CalcState, Event, NetState};
use crate::serial;
use eframe::egui::{self, Color32, CornerRadius, RichText};
use std::sync::mpsc::{self, Receiver, Sender};

const ACCENT: Color32 = Color32::from_rgb(96, 165, 250);
const OK: Color32 = Color32::from_rgb(74, 222, 128);
const WARN: Color32 = Color32::from_rgb(250, 200, 90);
const DIM: Color32 = Color32::from_rgb(128, 136, 160);

struct App {
    cfg: Config,
    bridge: Option<bridge::Handle>,
    tx: Sender<Event>,
    rx: Receiver<Event>,
    ports: Vec<(String, String, bool)>,
    password: String,
    show_password: bool,
    irc_port: String,
    calc: (CalcState, String),
    net: (NetState, String),
    status: String,
}

pub fn run() -> eframe::Result {
    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_inner_size([470.0, 520.0])
            .with_min_inner_size([420.0, 480.0])
            .with_app_id("saxce-bridge")
            .with_title("SAX-CE Bridge")
            .with_icon(eframe::icon_data::from_png_bytes(include_bytes!("../assets/icon.png")).unwrap_or_default()),
        ..Default::default()
    };
    eframe::run_native("SAX-CE Bridge", options, Box::new(|cc| Ok(Box::new(App::new(&cc.egui_ctx)))))
}

fn card(ui: &mut egui::Ui, title: &str, body: impl FnOnce(&mut egui::Ui)) {
    egui::Frame::group(ui.style())
        .corner_radius(CornerRadius::same(10))
        .inner_margin(14.0)
        .show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.label(RichText::new(title).strong().color(ACCENT));
            ui.add_space(6.0);
            body(ui);
        });
    ui.add_space(10.0);
}

fn dot(ui: &mut egui::Ui, color: Color32, text: &str) {
    ui.horizontal_wrapped(|ui| {
        let (r, painter) = ui.allocate_painter(egui::vec2(10.0, 14.0), egui::Sense::hover());
        painter.circle_filled(r.rect.center(), 4.5, color);
        ui.label(text);
    });
}

impl App {
    fn new(ctx: &egui::Context) -> Self {
        ctx.set_theme(egui::Theme::Dark);
        ctx.set_zoom_factor(1.1);
        let (tx, rx) = mpsc::channel();
        let cfg = Config::load();
        let mut app = App {
            irc_port: cfg.irc_port().to_string(),
            ports: serial::list(&cfg.0["extra_usb_ids"]),
            cfg,
            bridge: None,
            tx,
            rx,
            password: String::new(),
            show_password: false,
            calc: (CalcState::Off, String::new()),
            net: (NetState::Off, String::new()),
            status: "Ready.".into(),
        };
        if app.cfg.str("network") == "irc" {
            app.start(ctx); // nothing to type
        }
        app
    }

    fn start(&mut self, ctx: &egui::Context) {
        let sax = self.cfg.str("network") != "irc";
        if sax && (self.cfg.str("jid").trim().is_empty() || self.password.is_empty()) {
            self.status = "Enter your Cemetech username and password.".into();
            return;
        }
        match self.irc_port.trim().parse::<u16>() {
            Ok(p) => self.cfg.set("irc_port", p),
            Err(_) => {
                self.status = "The IRC port must be a number.".into();
                return;
            }
        }
        self.cfg.save();
        let (tx, ctx) = (self.tx.clone(), ctx.clone());
        let password = if sax { self.password.clone() } else { String::new() };
        self.bridge = Some(bridge::start(self.cfg.clone(), password, Box::new(move |e| {
            let _ = tx.send(e);
            ctx.request_repaint();
        })));
    }

    fn stop(&mut self) {
        self.bridge = None;
        self.calc = (CalcState::Off, String::new());
        self.net = (NetState::Off, String::new());
    }

    fn pump(&mut self) {
        while let Ok(e) = self.rx.try_recv() {
            match e {
                Event::Log(s) | Event::Status(s) => self.status = s,
                Event::Calc(state, detail) => {
                    if state == CalcState::Ok {
                        self.cfg.set("last_nick", detail.clone()); // so saving keeps it
                    }
                    self.calc = (state, detail);
                }
                Event::Net(state, detail) => self.net = (state, detail),
                Event::Failed => self.bridge = None, // unlock the fields
                Event::Chat { .. } => {}             // the chat is on the calculator
            }
        }
    }

    fn calculator(&mut self, ui: &mut egui::Ui) {
        let port = self.cfg.str("port");
        let shown = self.ports.iter().find(|p| p.0 == port)
            .map_or("Automatic".to_string(), |p| format!("{} – {}", p.0, p.1));
        ui.horizontal(|ui| {
            ui.label("Port");
            let mut chosen = port.clone();
            egui::ComboBox::from_id_salt("port").width(270.0).selected_text(shown).show_ui(ui, |ui| {
                ui.selectable_value(&mut chosen, String::new(), "Automatic");
                for (dev, desc, calc) in &self.ports {
                    let tag = if *calc { " (calculator)" } else { "" };
                    ui.selectable_value(&mut chosen, dev.clone(), format!("{dev} – {desc}{tag}"));
                }
            });
            if chosen != port {
                self.cfg.set("port", chosen);
            }
            if ui.button("Refresh").clicked() {
                self.ports = serial::list(&self.cfg.0["extra_usb_ids"]);
            }
        });
        ui.add_space(4.0);
        match &self.calc {
            (CalcState::Ok, n) => dot(ui, OK, &format!("Connected as {n}")),
            (CalcState::Linked, d) => dot(ui, WARN, &format!("Port {d} open, waiting for SAXCE")),
            (CalcState::Off, why) if !why.is_empty() => dot(ui, Color32::LIGHT_RED, why),
            _ => dot(ui, DIM, "Not connected"),
        }
        if let Some(b) = &self.bridge {
            ui.add_space(4.0);
            ui.horizontal(|ui| {
                if ui.button("Connect").clicked() {
                    self.cfg.save();
                    b.send(Command::Serial(self.cfg.str("port")));
                }
                if ui.add_enabled(self.calc.0 != CalcState::Off, egui::Button::new("Disconnect")).clicked() {
                    b.send(Command::SerialOff);
                }
            });
        }
    }

    fn field(&mut self, ui: &mut egui::Ui, label: &str, key: &str, hint: &str) {
        ui.label(label);
        let mut v = self.cfg.str(key);
        if ui.add(egui::TextEdit::singleline(&mut v).hint_text(hint).desired_width(240.0)).changed() {
            self.cfg.set(key, v);
        }
        ui.end_row();
    }

    fn connection(&mut self, ui: &mut egui::Ui) {
        ui.add_enabled_ui(self.bridge.is_none(), |ui| {
            let mut network = self.cfg.str("network");
            ui.horizontal(|ui| {
                ui.radio_value(&mut network, "xmpp".to_string(), "SAX (Cemetech account)");
                ui.radio_value(&mut network, "irc".to_string(), "IRC relay");
            });
            self.cfg.set("network", network.clone());
            ui.add_space(6.0);
            egui::Grid::new("fields").num_columns(2).spacing([12.0, 8.0]).show(ui, |ui| {
                if network != "irc" {
                    self.field(ui, "Username", "jid", "");
                    ui.label("Password");
                    ui.horizontal(|ui| {
                        ui.add(egui::TextEdit::singleline(&mut self.password)
                            .password(!self.show_password).desired_width(184.0));
                        ui.checkbox(&mut self.show_password, "Show");
                    });
                    ui.end_row();
                    self.field(ui, "Room", "room", "automatic");
                    self.field(ui, "Name in chat", "chat_name", "automatic");
                } else {
                    self.field(ui, "Server", "server", "irc.efnet.org");
                    ui.label("Port");
                    ui.horizontal(|ui| {
                        ui.add(egui::TextEdit::singleline(&mut self.irc_port).desired_width(80.0));
                        let mut tls = self.cfg.tls();
                        if ui.checkbox(&mut tls, "TLS").changed() {
                            self.cfg.set("tls", tls);
                        }
                    });
                    ui.end_row();
                    self.field(ui, "Channel", "channel", "#cemetech");
                }
            });
        });
        ui.add_space(8.0);
        match &self.net {
            (NetState::Joined, d) => dot(ui, OK, &format!("Connected: {d}")),
            (NetState::Connecting, d) => dot(ui, WARN, &format!("Connecting: {d}")),
            (NetState::Down, d) => dot(ui, Color32::LIGHT_RED, &format!("Disconnected: {d}")),
            (NetState::Off, _) => dot(ui, DIM, "Stopped"),
        }
    }
}

impl eframe::App for App {
    fn logic(&mut self, _ctx: &egui::Context, _frame: &mut eframe::Frame) {
        self.pump();
    }

    fn ui(&mut self, ui: &mut egui::Ui, _frame: &mut eframe::Frame) {
        egui::Panel::bottom("status").show(ui, |ui| {
            ui.add_space(3.0);
            ui.label(RichText::new(&self.status).color(DIM));
            ui.add_space(3.0);
        });
        egui::CentralPanel::default().show(ui, |ui| {
            egui::ScrollArea::vertical().show(ui, |ui| {
                card(ui, "Calculator", |ui| self.calculator(ui));
                card(ui, "Chat connection", |ui| self.connection(ui));
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Min), |ui| {
                    let running = self.bridge.is_some();
                    let label = if running { "Stop" } else { "Start" };
                    let button = egui::Button::new(RichText::new(label).strong().color(Color32::BLACK))
                        .fill(ACCENT)
                        .min_size(egui::vec2(100.0, 30.0));
                    let enter = !running && ui.input(|i| i.key_pressed(egui::Key::Enter));
                    if ui.add(button).clicked() || enter {
                        if running {
                            self.stop();
                        } else {
                            self.start(&ui.ctx().clone());
                        }
                    }
                });
            });
        });
    }
}
