//! Runs the administrator part in its own process and passes on what it reports.
use crate::{lang::{self, t, tf}, user};
use std::{
    io::{BufRead, BufReader, Read},
    process::{Command, Stdio},
};

#[derive(Clone, Debug, PartialEq)]
pub enum Event {
    Step(String),
    Log(String),
    Warning(String),
    Needs(String),
    Failed(String),
    /// The password prompt was closed.
    Declined,
    Done,
}

#[derive(Clone, Copy, Debug)]
pub struct Choices {
    pub openrazer: bool,
    pub at_login: bool,
    pub icon: bool,
    /// What was chosen in the window, for the application to speak too.
    pub language: Option<&'static str>,
}

pub fn parse(line: &str) -> Option<Event> {
    let v: serde_json::Value = serde_json::from_str(line).ok()?;
    let (kind, text) = v.as_object()?.iter().next()?;
    let text = text.as_str()?.to_string();
    Some(match kind.as_str() {
        "step" => Event::Step(text),
        "log" => Event::Log(text),
        "warning" => Event::Warning(text),
        "needs" => Event::Needs(text),
        "failed" => Event::Failed(text),
        "done" => Event::Done,
        _ => return None,
    })
}

fn elevated(ask: &str, args: &[&str], tell: &mut dyn FnMut(Event)) -> bool {
    let me = std::env::current_exe().unwrap_or_default();
    let child = Command::new(ask).arg(&me).arg("root").args(args).args(["--language", lang::now()])
        .stdout(Stdio::piped()).stderr(Stdio::piped()).stdin(Stdio::inherit()).spawn();
    let mut child = match child {
        Ok(c) => c,
        Err(e) => {
            tell(Event::Failed(tf(
                "{program} is needed to ask for your password, and it could not be started: {reason}",
                &[("program", ask), ("reason", &e.to_string())])));
            return false;
        }
    };
    let mut stderr = child.stderr.take().unwrap();
    let errors = std::thread::spawn(move || {
        let mut text = String::new();
        let _ = stderr.read_to_string(&mut text);
        text
    });
    let (mut done, mut told) = (false, false);
    for event in BufReader::new(child.stdout.take().unwrap()).lines().map_while(Result::ok).filter_map(|l| parse(&l)) {
        match event {
            Event::Done => done = true, // the user's part is still to come
            Event::Failed(_) => {
                told = true;
                tell(event);
            }
            other => tell(other),
        }
    }
    let code = child.wait().ok().and_then(|s| s.code());
    let errors = errors.join().unwrap_or_default();
    if !done && !told {
        tell(match (ask, code) {
            ("pkexec", Some(126)) => Event::Declined,
            ("pkexec", Some(127)) => Event::Failed(tf(
                "Your desktop could not ask for the administrator password. Open a terminal and run: {command}",
                &[("command", &format!("{} --cli", me.display()))])),
            _ => Event::Failed(errors.trim().lines().last().unwrap_or(t("The installation stopped unexpectedly.")).to_string()),
        });
    }
    done
}

pub fn install(ask: &str, c: Choices, mut tell: impl FnMut(Event)) {
    let mut args = vec!["install"];
    if c.openrazer {
        args.push("--openrazer");
    }
    if elevated(ask, &args, &mut tell) {
        tell(Event::Step("finish".into()));
        if let Err(e) = user::finish(c.at_login, c.icon, c.openrazer) {
            tell(Event::Warning(e));
        }
        if let Some(code) = c.language {
            user::language(code);
        }
        if c.at_login {
            user::start(&["--tray"]); // the first time, and after an update
        }
        tell(Event::Done);
    }
}

pub fn uninstall(ask: &str, mut tell: impl FnMut(Event)) {
    if elevated(ask, &["uninstall"], &mut tell) {
        user::remove();
        tell(Event::Done);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lines() {
        assert_eq!(parse(r#"{"step":"openrazer"}"#), Some(Event::Step("openrazer".into())));
        assert_eq!(parse(r#"{"done":""}"#), Some(Event::Done));
        assert_eq!(parse("plain text"), None);
    }
}
