//! The window. On the left, the user's own devices, dark until the installation lights them one by one.
use crate::{
    lang::{self, t, tf},
    root::MOK_PASSWORD,
    system::{Family, Razer, System},
    user,
    work::{self, Choices, Event},
};
use eframe::egui::{
    self, Align, Align2, Color32, CornerRadius, FontData, FontDefinitions, FontFamily, FontId, Frame, Layout, Margin,
    Pos2, Rect, RichText, Sense, Stroke, StrokeKind, TextureHandle, Ui, Vec2, pos2, vec2,
};
use std::{collections::HashMap, sync::Arc, sync::mpsc, time::Instant};

const BLACK: Color32 = Color32::from_rgb(0, 0, 0);
const SURFACE: Color32 = Color32::from_rgb(0x15, 0x17, 0x15);
const RAISED: Color32 = Color32::from_rgb(0x23, 0x26, 0x23);
const LINE: Color32 = Color32::from_rgb(0x34, 0x38, 0x34);
const TEXT: Color32 = Color32::from_rgb(0xec, 0xee, 0xeb);
const MUTED: Color32 = Color32::from_rgb(0x96, 0x9c, 0x95);
const ACCENT: Color32 = Color32::from_rgb(0x44, 0xd6, 0x2c);
const WARN: Color32 = Color32::from_rgb(0xe8, 0xb2, 0x3a);

const STEPS: [&str; 5] = ["dependencies", "openrazer", "application", "access", "finish"];

macro_rules! art {
    ($($kind:literal),*) => {
        [$(($kind, include_bytes!(concat!("../art/", $kind, "-off.png")).as_slice(),
                   include_bytes!(concat!("../art/", $kind, "-on.png")).as_slice())),*]
    };
}
static ART: [(&str, &[u8], &[u8]); 9] =
    art!("accessory", "headset", "keyboard", "keypad", "microphone", "mouse", "mousemat", "speaker", "webcam");

pub fn step_name(id: &str) -> &'static str {
    match id {
        "dependencies" => t("Getting what RazerHub needs"),
        "openrazer" => t("Installing OpenRazer's kernel driver"),
        "application" => t("Installing RazerHub"),
        "access" => t("Giving you access to your devices"),
        "finish" => t("Setting it up for you"),
        "remove" => t("Removing RazerHub"),
        _ => t("Working"),
    }
}

#[derive(Clone, Copy, PartialEq, Debug)]
enum Page {
    Welcome,
    Choices,
    Working,
    Done,
    Failed,
    Removed,
}

struct Installer {
    system: System,
    page: Page,
    choices: Choices,
    removing: bool,
    steps: Vec<String>,
    log: Vec<String>,
    show_log: bool,
    warnings: Vec<String>,
    needs: Vec<String>,
    error: String,
    events: Option<mpsc::Receiver<Event>>,
    art: HashMap<&'static str, (TextureHandle, TextureHandle)>,
    lit: f32,
    started: Instant,
    demo: bool,
}

pub fn run(demo: Option<String>) -> eframe::Result {
    let icon = image::load_from_memory(include_bytes!("../../razerhub/assets/icons/razerhub-128.png")).unwrap().to_rgba8();
    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default().with_title("RazerHub installer").with_app_id("razerhub-installer")
            .with_inner_size([1000.0, 690.0]).with_min_inner_size([880.0, 580.0])
            .with_icon(egui::IconData { width: icon.width(), height: icon.height(), rgba: icon.into_raw() }),
        ..Default::default()
    };
    eframe::run_native("razerhub-installer", options, Box::new(move |cc| Ok(Box::new(Installer::new(&cc.egui_ctx, demo)))))
}

fn texture(ctx: &egui::Context, name: String, png: &[u8]) -> TextureHandle {
    let image = image::load_from_memory(png).unwrap().to_rgba8();
    let size = [image.width() as usize, image.height() as usize];
    ctx.load_texture(name, egui::ColorImage::from_rgba_unmultiplied(size, &image), egui::TextureOptions::LINEAR)
}

fn style(ctx: &egui::Context) {
    let mut fonts = FontDefinitions::empty();
    let own = |bytes: &'static [u8]| Arc::new(FontData::from_static(bytes));
    fonts.font_data.insert("semibold".into(), own(include_bytes!("../../razerhub/assets/fonts/SairaSemiCondensed-SemiBold.ttf")));
    fonts.font_data.insert("medium".into(), own(include_bytes!("../../razerhub/assets/fonts/SairaSemiCondensed-Medium.ttf")));
    fonts.families.insert(FontFamily::Name("display".into()), vec!["semibold".into()]);
    // Running text in the desktop's own fonts, as in the application; ours when there is none to be found.
    for (family, pattern) in [(FontFamily::Proportional, "sans-serif:lang=en:weight=80:slant=0"), (FontFamily::Monospace, "monospace")] {
        let mut names = vec!["medium".to_string()];
        let file = crate::system::output("fc-match", &["-f", "%{file}", pattern]);
        if let (true, Ok(bytes)) = (file.ends_with(".ttf") || file.ends_with(".otf"), std::fs::read(&file)) {
            fonts.font_data.insert(pattern.into(), Arc::new(FontData::from_owned(bytes)));
            names.insert(0, pattern.into());
        }
        fonts.families.insert(family, names);
    }
    ctx.set_fonts(fonts);
    ctx.set_theme(egui::Theme::Dark);
    ctx.all_styles_mut(|s| {
        s.interaction.selectable_labels = false;
        s.spacing.item_spacing = vec2(10.0, 8.0);
        s.spacing.button_padding = vec2(18.0, 9.0);
        s.text_styles.insert(egui::TextStyle::Body, FontId::proportional(14.5));
        s.text_styles.insert(egui::TextStyle::Button, FontId::proportional(14.5));
        let v = &mut s.visuals;
        v.panel_fill = SURFACE;
        v.override_text_color = Some(TEXT);
        v.selection.bg_fill = ACCENT.gamma_multiply(0.35);
        for (w, fill, line) in [(&mut v.widgets.inactive, RAISED, LINE), (&mut v.widgets.hovered, RAISED, MUTED),
                                (&mut v.widgets.active, LINE, ACCENT)] {
            (w.weak_bg_fill, w.bg_fill, w.bg_stroke) = (fill, fill, Stroke::new(1.0, line));
            (w.corner_radius, w.expansion) = (CornerRadius::same(4), 0.0);
        }
    });
}

fn display(size: f32) -> FontId {
    FontId::new(size, FontFamily::Name("display".into()))
}

fn title(ui: &mut Ui, text: &str) {
    ui.label(RichText::new(text).font(display(30.0)));
    ui.add_space(4.0);
}

fn heading(ui: &mut Ui, text: &str) {
    ui.label(RichText::new(text).font(display(17.0)));
}

fn quiet(ui: &mut Ui, text: impl Into<String>) {
    ui.label(RichText::new(text).color(MUTED));
}

fn primary(ui: &mut Ui, text: &str) -> bool {
    let button = egui::Button::new(RichText::new(text).color(BLACK).font(display(16.0))).fill(ACCENT).stroke(Stroke::NONE);
    ui.add(button).clicked()
}

/// A line with a switch at its right end. The whole line can be clicked.
fn option(ui: &mut Ui, name: &str, text: &str, on: &mut bool, locked: Option<&str>) {
    let start = ui.cursor().min;
    let width = ui.available_width();
    let inner = ui.scope(|ui| {
        ui.set_max_width(width - 90.0);
        ui.spacing_mut().item_spacing.y = 3.0;
        heading(ui, name);
        quiet(ui, text);
    });
    let rect = Rect::from_min_size(start, vec2(width, inner.response.rect.height()));
    if let Some(note) = locked {
        ui.painter().text(pos2(rect.right(), rect.top() + 4.0), Align2::RIGHT_TOP, note, FontId::proportional(13.0), MUTED);
    } else {
        let response = ui.interact(rect, ui.scope_id().with(name), Sense::click());
        if response.clicked() {
            *on = !*on;
        }
        response.widget_info(|| egui::WidgetInfo::selected(egui::accesskit::Role::CheckBox, true, *on, name));
        let t = ui.ctx().animate_bool(response.id, *on);
        let track = Rect::from_min_size(pos2(rect.right() - 42.0, rect.top() + 3.0), vec2(42.0, 22.0));
        let fill = LINE.lerp_to_gamma(ACCENT, t);
        ui.painter().rect_filled(track, 11.0, fill);
        if response.hovered() || response.has_focus() {
            ui.painter().rect_stroke(track.expand(2.0), 13.0, Stroke::new(1.0, MUTED), StrokeKind::Outside);
        }
        ui.painter().circle_filled(pos2(track.left() + 11.0 + 20.0 * t, track.center().y), 8.0, if *on { BLACK } else { TEXT });
    }
    ui.add_space(10.0);
}

/// Starts in the system's language; the application keeps what is chosen here.
fn language(ui: &mut Ui) {
    let name = lang::LANGUAGES.iter().find(|l| l.0 == lang::now()).unwrap().1;
    let list = egui::ComboBox::from_id_salt("language").selected_text(name).width(170.0).height(300.0);
    let response = list.show_ui(ui, |ui| {
        for (code, name, _) in lang::LANGUAGES {
            if ui.selectable_label(code == lang::now(), name).clicked() {
                lang::set(code);
            }
        }
    }).response;
    response.widget_info(|| egui::WidgetInfo::labeled(egui::accesskit::Role::ComboBox, true, t("Language")));
}

impl Installer {
    fn new(ctx: &egui::Context, demo: Option<String>) -> Self {
        style(ctx);
        let system = System::probe();
        let art = ART.iter().map(|(kind, off, on)| {
            (*kind, (texture(ctx, format!("{kind}-off"), off), texture(ctx, format!("{kind}-on"), on)))
        }).collect();
        let mut me = Installer {
            choices: Choices { openrazer: false, at_login: true, icon: true, language: None },
            system, art, page: Page::Welcome, removing: false, steps: vec![], log: vec![], show_log: false, warnings: vec![],
            needs: vec![], error: String::new(), events: None, lit: 0.0, started: Instant::now(), demo: demo.is_some(),
        };
        if let Some(page) = demo {
            me.pretend(&page);
        }
        me
    }

    /// Any page with made-up results, to look at it without installing anything.
    fn pretend(&mut self, page: &str) {
        let razer = |name: &str, kind: &str| Razer { name: name.into(), kind: kind.into() };
        self.system.installed = None;
        self.system.openrazer = false;
        self.choices.openrazer = page == "choices-ubuntu";
        self.log = vec!["$ dnf install -y openrazer-meta".into(), "Installing openrazer-daemon".into()];
        match page {
            "choices" => self.page = Page::Choices,
            "choices-ubuntu" => {
                (self.system.family, self.system.pretty) = (Family::Ubuntu, "Ubuntu 26.04 LTS".into());
                self.system.secure_boot = true;
                self.system.devices = vec![razer("Razer DeathAdder V2", "mouse")];
                self.page = Page::Choices;
            }
            "working" => {
                self.page = Page::Working;
                self.steps = STEPS[..3].iter().map(|s| s.to_string()).collect();
            }
            "blue-screen" => (self.page, self.needs) = (Page::Done, vec!["blue-screen".into(), "restart".into()]),
            "done" => self.page = Page::Done,
            "restart" => (self.page, self.needs) = (Page::Done, vec!["login".into(), "restart".into()]),
            "failed" => {
                self.page = Page::Failed;
                self.error = "“dnf install -y” failed: No match for argument: openrazer-meta".into();
            }
            "empty" => self.system.devices.clear(),
            _ => {}
        }
    }

    fn begin(&mut self, ctx: &egui::Context, removing: bool) {
        self.page = Page::Working;
        self.removing = removing;
        self.steps.clear();
        self.log.clear();
        self.warnings.clear();
        self.needs.clear();
        self.lit = 0.0;
        if self.demo {
            return;
        }
        let (tx, rx) = mpsc::channel();
        self.events = Some(rx);
        let (ctx, choices) = (ctx.clone(), Choices { language: Some(lang::now()), ..self.choices });
        std::thread::spawn(move || {
            let tell = |e| {
                let _ = tx.send(e);
                ctx.request_repaint();
            };
            if removing { work::uninstall("pkexec", tell) } else { work::install("pkexec", choices, tell) }
        });
    }

    fn receive(&mut self) {
        while let Some(event) = self.events.as_ref().and_then(|rx| rx.try_recv().ok()) {
            match event {
                Event::Step(s) => self.steps.push(s),
                Event::Log(l) => self.log.push(l),
                Event::Warning(w) => self.warnings.push(w),
                Event::Needs(n) => self.needs.push(n),
                Event::Failed(e) => (self.error, self.page) = (e, Page::Failed),
                Event::Declined => self.page = if self.removing { Page::Welcome } else { Page::Choices },
                Event::Done => self.page = if self.removing { Page::Removed } else { Page::Done },
            }
        }
    }

    fn plan(&self) -> Vec<&'static str> {
        STEPS.into_iter().filter(|s| *s != "openrazer" || self.choices.openrazer).collect()
    }

    // ------------------------------------------------------------ the user's devices

    fn stage(&mut self, ui: &mut Ui) {
        let area = ui.max_rect();
        let mut devices = self.system.devices.clone();
        if devices.is_empty() {
            devices = ["mouse", "keyboard", "headset", "webcam"]
                .map(|k| Razer { name: String::new(), kind: k.into() }).to_vec();
        }
        devices.truncate(6);
        let n = devices.len();
        // Lit devices follow the finished steps; at the end all are on.
        let target = match self.page {
            Page::Done => n as f32,
            Page::Working if !self.removing => {
                n as f32 * (self.steps.len().saturating_sub(1)) as f32 / self.plan().len() as f32
            }
            Page::Failed => self.lit,
            _ => 0.0,
        };
        let step = ui.input(|i| i.stable_dt).min(0.1) * 1.6;
        self.lit += (target - self.lit).clamp(-step, step);
        if (target - self.lit).abs() > 0.001 {
            ui.ctx().request_repaint();
        }
        let columns = if n <= 2 { 1 } else { 2 };
        let rows = n.div_ceil(columns);
        let inner = area.shrink2(vec2(26.0, 34.0));
        let cell = vec2(inner.width() / columns as f32, (inner.height() / rows as f32).min(300.0));
        let top = inner.center().y - cell.y * rows as f32 / 2.0;
        for (i, d) in devices.iter().enumerate() {
            let alone = columns == 2 && i == n - 1 && n % 2 == 1;
            let x = if alone { inner.center().x - cell.x / 2.0 } else { inner.left() + (i % columns) as f32 * cell.x };
            let slot = Rect::from_min_size(pos2(x, top + (i / columns) as f32 * cell.y), cell).shrink(6.0);
            let on = (self.lit - i as f32).clamp(0.0, 1.0);
            let picture = Rect::from_min_max(slot.min, pos2(slot.right(), slot.bottom() - 26.0));
            let k = (picture.width() / 4.0).min(picture.height() / 3.0);
            let picture = Rect::from_center_size(picture.center(), vec2(4.0 * k, 3.0 * k));
            let (off, lit) = self.art.get(d.kind.as_str()).or(self.art.get("accessory")).unwrap();
            let uv = Rect::from_min_max(Pos2::ZERO, pos2(1.0, 1.0));
            ui.painter().image(off.id(), picture, uv, Color32::WHITE);
            if on > 0.0 {
                ui.painter().image(lit.id(), picture, uv, Color32::WHITE.gamma_multiply(on));
            }
            let name = d.name.strip_prefix("Razer ").unwrap_or(&d.name);
            ui.painter().text(pos2(slot.center().x, slot.bottom()), Align2::CENTER_BOTTOM, name, display(14.0),
                              MUTED.lerp_to_gamma(TEXT, on));
        }
    }

    // ------------------------------------------------------------ pages

    fn welcome(&mut self, ui: &mut Ui) {
        ui.horizontal(|ui| {
            title(ui, "RazerHub");
            ui.with_layout(Layout::right_to_left(Align::Center), language);
        });
        ui.label(t("Lighting, sound, buttons and webcam settings for your Razer hardware, on Linux. Free, and open source."));
        ui.add_space(18.0);
        let n = self.system.devices.len();
        heading(ui, &match n {
            0 => t("No Razer hardware is plugged in").to_string(),
            1 => t("Your Razer device was found").to_string(),
            _ => tf("{n} Razer devices were found", &[("n", &n.to_string())]),
        });
        quiet(ui, if n == 0 { t("You can install RazerHub now. It recognizes devices when you plug them in.") }
                  else { t("They light up on the left as the installation moves forward.") });
        ui.add_space(14.0);
        heading(ui, &self.system.pretty.clone());
        if let Some(why) = self.system.blocker() {
            ui.colored_label(WARN, why);
        } else if let Some(v) = &self.system.installed {
            let new = env!("RAZERHUB_VERSION");
            quiet(ui, if v == new { tf("RazerHub {v} is installed. Installing again repairs it; your profiles stay.", &[("v", v)]) }
                      else { tf("RazerHub is installed ({v}). This updates it to {new}; your profiles stay.", &[("v", v), ("new", new)]) });
        } else {
            quiet(ui, t("Supported by this installer."));
        }
    }

    fn choose(&mut self, ui: &mut Ui) {
        title(ui, t("What gets installed"));
        let mut yes = true;
        option(ui, "RazerHub", t("The application, the packages it is built on, and the OpenRazer project's driver for keyboards, mice and \
                                 mousepads. The driver runs as an ordinary program, so nothing is added to the kernel."), &mut yes, Some(t("Always")));
        option(ui, t("Start with the computer"), t("Keeps your settings applied, from the system tray."), &mut self.choices.at_login, None);
        option(ui, t("Icon on the desktop"), t("RazerHub is in the application menu either way."), &mut self.choices.icon, None);
        option(ui, t("OpenRazer's kernel driver"), t("Not needed. Choose it if a device does not work without it, or to block Alt+Tab, Alt+F4 and \
                the Super key in game mode. It comes from the OpenRazer project's own repository, which is added to your system."),
               &mut self.choices.openrazer, self.system.openrazer.then_some(t("Already installed")));
        if self.choices.openrazer && self.system.secure_boot && !self.system.openrazer {
            if self.system.family == Family::Fedora {
                heading(ui, t("Secure Boot is on"));
                quiet(ui, t("It can stay on, and games such as Fortnite ask for it. The driver then needs a signature: \
                           the last page opens an assistant for that."));
            } else if self.system.enroll_key() {
                heading(ui, t("Secure Boot is on"));
                quiet(ui, t("It can stay on. You will confirm the driver's key once, on a blue screen at the next restart; \
                           the last page shows how. Fortnite's anti-cheat does not accept computers with a key of their \
                           own. If you play it, leave this driver out."));
            }
        }
    }

    fn working(&mut self, ui: &mut Ui) {
        title(ui, if self.removing { t("Removing RazerHub") } else { t("Installing") });
        if self.steps.is_empty() {
            ui.label(t("Enter your password in the window that your system opens."));
        } else {
            quiet(ui, t("This takes a few minutes. You can keep using the computer."));
        }
        ui.add_space(16.0);
        let plan = if self.removing { vec!["remove"] } else { self.plan() };
        let now = self.steps.len();
        for (i, id) in plan.iter().enumerate() {
            let (state, color) = if i + 1 < now { (2, TEXT) } else if i + 1 == now { (1, TEXT) } else { (0, MUTED) };
            ui.horizontal(|ui| {
                let (r, _) = ui.allocate_exact_size(Vec2::splat(22.0), Sense::hover());
                self.mark(ui, r.center(), state);
                ui.label(RichText::new(step_name(id)).font(display(17.0)).color(color));
            });
            ui.add_space(4.0);
        }
        self.warnings(ui);
        ui.add_space(10.0);
        self.log(ui);
    }

    fn mark(&self, ui: &Ui, c: Pos2, state: u8) {
        let p = ui.painter();
        match state {
            2 => {
                p.circle_filled(c, 9.0, ACCENT);
                p.line(vec![c + vec2(-4.0, 0.0), c + vec2(-1.0, 3.5), c + vec2(4.5, -3.0)], Stroke::new(2.0, BLACK));
            }
            1 => {
                let t = self.started.elapsed().as_secs_f32() * 4.0;
                p.circle_stroke(c, 8.0, Stroke::new(2.0, LINE));
                let arc = (0..=14).map(|i| {
                    let a = t + i as f32 * 0.12;
                    c + vec2(a.cos(), a.sin()) * 8.0
                }).collect();
                p.line(arc, Stroke::new(2.0, ACCENT));
                ui.ctx().request_repaint_after(std::time::Duration::from_millis(33));
            }
            _ => { p.circle_stroke(c, 8.0, Stroke::new(1.5, LINE)); }
        }
    }

    fn warnings(&self, ui: &mut Ui) {
        for w in &self.warnings {
            ui.colored_label(WARN, w);
        }
    }

    fn log(&mut self, ui: &mut Ui) {
        if self.log.is_empty() {
            return;
        }
        if ui.link(RichText::new(if self.show_log { t("Hide details") } else { t("Show details") }).color(MUTED)).clicked() {
            self.show_log = !self.show_log;
        }
        if self.show_log {
            Frame::new().fill(BLACK).corner_radius(4).inner_margin(Margin::same(10)).show(ui, |ui| {
                egui::ScrollArea::both().stick_to_bottom(true).auto_shrink([false, false])
                    .max_height((ui.available_height() - 20.0).max(80.0)).show(ui, |ui| {
                        ui.style_mut().wrap_mode = Some(egui::TextWrapMode::Extend);
                        for line in &self.log {
                            ui.label(RichText::new(line).font(FontId::monospace(12.0)).color(MUTED));
                        }
                    });
            });
        }
    }

    fn done(&mut self, ui: &mut Ui) {
        let need = |n: &str| self.needs.iter().any(|x| x == n);
        if need("blue-screen") {
            title(ui, t("One restart to go"));
            ui.label(t("When the computer restarts it stops at a blue screen, once, and waits 10 seconds for you. \
                      This is what it will look like:"));
            ui.add_space(8.0);
            blue_screens(ui);
            ui.add_space(6.0);
            quiet(ui, t("Nothing shows while you type the password. Take a photo of this page with your phone. If you miss the blue screen, nothing breaks: \
                       run this installer again."));
        } else if need("restart") {
            title(ui, t("RazerHub is installed"));
            ui.label(t("Restart the computer once, so that the new driver starts and you get access to your devices. \
                      RazerHub will be waiting for you in the system tray."));
            if self.system.secure_boot && self.system.family == Family::Fedora {
                ui.add_space(14.0);
                heading(ui, t("Secure Boot is on"));
                quiet(ui, t("The driver needs a signature your computer trusts. The assistant takes you through it, \
                           and leaves the system ready for Fortnite's anti-cheat."));
            }
        } else {
            title(ui, t("RazerHub is installed"));
            ui.label(t("Your devices are ready."));
            if need("login") {
                ui.add_space(8.0);
                quiet(ui, t("Log out and back in to use key remapping and macros."));
            }
        }
        ui.add_space(8.0);
        self.warnings(ui);
        if !self.warnings.is_empty() {
            self.log(ui);
        }
    }

    fn failed(&mut self, ui: &mut Ui) {
        title(ui, if self.removing { t("RazerHub could not be removed") } else { t("The installation stopped") });
        ui.colored_label(WARN, &self.error);
        ui.add_space(6.0);
        quiet(ui, t("Check your internet connection and that no other program is installing software, then try again."));
        ui.add_space(8.0);
        self.log(ui);
    }

    // ------------------------------------------------------------ buttons

    fn buttons(&mut self, ui: &mut Ui) {
        let ctx = ui.ctx().clone();
        let close = |ctx: &egui::Context| ctx.send_viewport_cmd(egui::ViewportCommand::Close);
        match self.page {
            Page::Welcome => {
                if self.system.blocker().is_some() {
                    if ui.button(t("Close")).clicked() {
                        close(&ctx);
                    }
                    return;
                }
                if primary(ui, t("Continue")) {
                    self.page = Page::Choices;
                }
                if self.system.installed.is_some() && ui.button(t("Remove RazerHub")).clicked() {
                    self.begin(&ctx, true);
                }
            }
            Page::Choices => {
                if primary(ui, t("Install")) {
                    self.begin(&ctx, false);
                }
                if ui.button(t("Back")).clicked() {
                    self.page = Page::Welcome;
                }
            }
            Page::Working => {}
            Page::Done => {
                let restart = self.needs.iter().any(|n| n == "restart");
                if restart && self.system.secure_boot && self.system.family == Family::Fedora {
                    if primary(ui, t("Open the Secure Boot assistant")) {
                        user::start(&["secureboot"]);
                        close(&ctx);
                    }
                    if ui.button(t("Restart later")).clicked() {
                        close(&ctx);
                    }
                } else if restart {
                    if primary(ui, t("Restart now")) && !self.demo {
                        user::restart_computer();
                    }
                    if ui.button(t("Later")).clicked() {
                        close(&ctx);
                    }
                } else if primary(ui, t("Open RazerHub")) {
                    user::start(&[]);
                    close(&ctx);
                }
            }
            Page::Failed => {
                if primary(ui, t("Try again")) {
                    self.begin(&ctx, self.removing);
                }
                if ui.button(t("Copy the details")).clicked() {
                    ctx.copy_text(format!("{}\n{}\n\n{}", self.system.pretty, self.error, self.log.join("\n")));
                }
            }
            Page::Removed => {
                if primary(ui, t("Close")) {
                    close(&ctx);
                }
            }
        }
    }
}

/// The firmware's key manager, page by page, with what to choose.
fn blue_screens(ui: &mut Ui) {
    let pages: [(&str, &[(&str, bool)], String); 6] = [
        ("", &[("Press any key to", false), ("perform MOK management", false)], t("Press any key").into()),
        ("", &[("Continue boot", false), ("Enroll MOK", true)], t("Choose Enroll MOK").into()),
        ("", &[("View key 0", false), ("Continue", true)], t("Choose Continue").into()),
        ("Enroll the key(s)?", &[("No", false), ("Yes", true)], t("Choose Yes").into()),
        ("", &[("Password:", false)], tf("Type {password}, Enter", &[("password", MOK_PASSWORD)])),
        ("", &[("Reboot", true)], t("Choose Reboot").into()),
    ];
    let gap = 10.0;
    let width = ((ui.available_width() - 2.0 * gap) / 3.0).min(190.0);
    for (r, row) in pages.chunks(3).enumerate() {
        ui.horizontal(|ui| {
            ui.spacing_mut().item_spacing.x = gap;
            for (i, (head, lines, what)) in row.iter().enumerate() {
                let (rect, _) = ui.allocate_exact_size(vec2(width, 106.0), Sense::hover());
                let screen = Rect::from_min_size(rect.min, vec2(width, 78.0));
                let p = ui.painter();
                p.rect_filled(screen, 4.0, Color32::from_rgb(0, 0, 0xa8));
                let mut y = screen.top() + if head.is_empty() { 20.0 } else { 10.0 };
                let font = FontId::monospace(10.0);
                if !head.is_empty() {
                    p.text(pos2(screen.center().x, y), Align2::CENTER_TOP, head, font.clone(), Color32::WHITE);
                    y += 20.0;
                }
                for (text, chosen) in *lines {
                    let line = Rect::from_min_size(pos2(screen.left() + 8.0, y), vec2(width - 16.0, 17.0));
                    let color = if *chosen {
                        p.rect_filled(line, 0.0, BLACK);
                        Color32::WHITE
                    } else {
                        Color32::WHITE
                    };
                    p.text(line.left_center() + vec2(5.0, 0.0), Align2::LEFT_CENTER, text, font.clone(), color);
                    y += 19.0;
                }
                p.text(pos2(rect.left(), rect.bottom()), Align2::LEFT_BOTTOM, format!("{}. {what}", r * 3 + i + 1),
                       FontId::proportional(13.0), TEXT);
            }
        });
        ui.add_space(4.0);
    }
}

impl eframe::App for Installer {
    fn ui(&mut self, ui: &mut Ui, _frame: &mut eframe::Frame) {
        self.receive();
        if self.page == Page::Working && !self.demo && ui.input(|i| i.viewport().close_requested()) {
            // Stopping a package manager halfway is what breaks systems.
            ui.ctx().send_viewport_cmd(egui::ViewportCommand::CancelClose);
        }
        let stage = ui.available_width() * 0.43;
        egui::Panel::left("stage").exact_size(stage).resizable(false).show_separator_line(false)
            .frame(Frame::new().fill(BLACK)).show(ui, |ui| self.stage(ui));
        egui::CentralPanel::default().frame(Frame::new().fill(SURFACE).inner_margin(Margin::symmetric(36, 32))).show(ui, |ui| {
            let full = ui.max_rect();
            let bar = Rect::from_min_max(pos2(full.left(), full.bottom() - 42.0), full.max);
            let content = Rect::from_min_max(full.min, pos2(full.right(), bar.top() - 14.0));
            ui.scope_builder(egui::UiBuilder::new().max_rect(content), |ui| {
                egui::ScrollArea::vertical().auto_shrink([false, false]).show(ui, |ui| {
                    ui.set_max_width(ui.available_width() - 12.0); // the scroll bar floats over the edge
                    match self.page {
                    Page::Welcome => self.welcome(ui),
                    Page::Choices => self.choose(ui),
                    Page::Working => self.working(ui),
                    Page::Done => self.done(ui),
                    Page::Failed => self.failed(ui),
                    Page::Removed => {
                        title(ui, t("RazerHub was removed"));
                        ui.label(t("Your profiles are kept in ~/.config/razerhub. If you installed OpenRazer's kernel driver, it \
                                  stays, since other programs may use it."));
                    }
                }});
            });
            ui.scope_builder(egui::UiBuilder::new().max_rect(bar).layout(Layout::right_to_left(Align::Center)),
                             |ui| self.buttons(ui));
        });
    }
}
