//! RazerHub's installer: a window for people, `--cli` for terminals, `root …` for its own administrator part.
mod lang;
mod root;
mod system;
mod ui;
mod user;
mod work;

use work::{Choices, Event};

const HELP: &str = "RazerHub installer

  razerhub-installer                 open the window
  razerhub-installer --cli           install from the terminal
      --kernel-driver                also install OpenRazer's kernel driver (not needed)
      --no-autostart                 do not start RazerHub at login
      --no-icon                      no icon on the desktop
  razerhub-installer --cli --uninstall
";

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let flag = |f: &str| args.iter().any(|a| a == f);
    if args.first().map(String::as_str) == Some("root") {
        std::process::exit(root::main(&args[1..]));
    }
    if flag("--help") || flag("-h") {
        print!("{HELP}");
    } else if flag("--version") {
        println!("{}", env!("RAZERHUB_VERSION"));
    } else if flag("--cli") {
        std::process::exit(cli(flag));
    } else {
        lang::set(&user::saved_language().unwrap_or_else(|| lang::of_system(|v| std::env::var(v).ok()).into()));
        let demo = args.iter().position(|a| a == "--demo").and_then(|i| args.get(i + 1)).cloned();
        if let Err(e) = ui::run(demo) {
            eprintln!("The window could not be opened ({e}). Use the terminal instead: razerhub-installer --cli");
            std::process::exit(1);
        }
    }
}

fn cli(flag: impl Fn(&str) -> bool) -> i32 {
    let mut code = 1;
    let mut needs = Vec::new();
    let tell = |event: Event| match event {
        Event::Step(s) => println!("\x1b[1;32m==>\x1b[0m {}", ui::step_name(&s)),
        Event::Log(l) => println!("    {l}"),
        Event::Warning(w) => println!("\x1b[1;33m!!\x1b[0m {w}"),
        Event::Failed(e) => println!("\x1b[1;31mxx\x1b[0m {e}"),
        Event::Needs(n) => needs.push(n),
        Event::Declined => println!("Nothing was changed."),
        Event::Done => code = 0,
    };
    if flag("--uninstall") {
        work::uninstall("sudo", tell);
        return code;
    }
    let choices = Choices { openrazer: flag("--kernel-driver") && !system::openrazer_installed(), at_login: !flag("--no-autostart"), icon: !flag("--no-icon"), language: None };
    work::install("sudo", choices, tell);
    if code == 0 {
        println!("\nRazerHub is installed.");
        if needs.iter().any(|n| n == "blue-screen") {
            println!("Restart now. On the blue screen: any key, Enroll MOK, Continue, Yes, password {}, Reboot.", root::MOK_PASSWORD);
        } else if !needs.is_empty() {
            println!("Restart the computer to finish.");
        }
    }
    code
}
