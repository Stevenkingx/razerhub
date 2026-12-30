//! The installer in other languages. English is written in the code and is the key; the translations are the ones of the
//! application (razerhub/locale), so that a language is one file.
use std::{collections::HashMap, sync::{LazyLock, atomic::{AtomicUsize, Ordering}}};

/// Code, name, and its translations. The same list as in razerhub/i18n.py.
pub const LANGUAGES: [(&str, &str, &str); 6] = [
    ("en", "English", "{}"),
    ("es", "Español", include_str!("../../razerhub/locale/es.json")),
    ("pt", "Português (Brasil)", include_str!("../../razerhub/locale/pt.json")),
    ("fr", "Français", include_str!("../../razerhub/locale/fr.json")),
    ("de", "Deutsch", include_str!("../../razerhub/locale/de.json")),
    ("it", "Italiano", include_str!("../../razerhub/locale/it.json")),
];
static TEXTS: LazyLock<Vec<HashMap<String, String>>> =
    LazyLock::new(|| LANGUAGES.iter().map(|(_, _, json)| serde_json::from_str(json).unwrap_or_default()).collect());
static NOW: AtomicUsize = AtomicUsize::new(0);

/// What the system is set to, if the installer speaks it; else English. `get` reads an environment variable.
pub fn of_system(get: impl Fn(&str) -> Option<String>) -> &'static str {
    let first = ["LC_ALL", "LC_MESSAGES", "LANG"].iter().filter_map(|v| get(v)).find(|v| !v.is_empty()).unwrap_or_default();
    if matches!(first.split('.').next(), None | Some("" | "C" | "POSIX")) {
        return "en";
    }
    let wanted = get("LANGUAGE").unwrap_or_default();
    wanted.split(':').chain([first.as_str()]).find_map(|w| {
        let code = w.split(['_', '.', '@', '-']).next().unwrap_or("").to_lowercase();
        LANGUAGES.iter().find(|l| l.0 == code).map(|l| l.0)
    }).unwrap_or("en")
}

/// An unknown code is English.
pub fn set(code: &str) {
    NOW.store(LANGUAGES.iter().position(|l| l.0 == code).unwrap_or(0), Ordering::Relaxed);
}

pub fn now() -> &'static str {
    LANGUAGES[NOW.load(Ordering::Relaxed)].0
}

pub fn t(text: &'static str) -> &'static str {
    TEXTS[NOW.load(Ordering::Relaxed)].get(text).map(String::as_str).unwrap_or(text)
}

/// A text with named gaps: tf("Version {version}", &[("version", v)]).
pub fn tf(text: &'static str, values: &[(&str, &str)]) -> String {
    let mut out = String::new();
    let mut rest = t(text);
    while let Some((before, name, after)) = rest.split_once('{').and_then(|(b, r)| r.split_once('}').map(|(n, a)| (b, n, a))) {
        out += before;
        out += values.iter().find(|(n, _)| *n == name).map(|(_, v)| *v).unwrap_or("");
        rest = after;
    }
    out + rest
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn system_language() {
        let of = |vars: &[(&str, &str)]| of_system(|v| vars.iter().find(|(n, _)| *n == v).map(|(_, x)| x.to_string()));
        assert_eq!(of(&[("LANG", "es_MX.UTF-8")]), "es");
        assert_eq!(of(&[("LANG", "en_US.UTF-8"), ("LC_ALL", "pt_BR.UTF-8")]), "pt");
        assert_eq!(of(&[("LANG", "en_US.UTF-8"), ("LANGUAGE", "ca:fr")]), "fr");
        assert_eq!(of(&[("LANG", "C.UTF-8"), ("LANGUAGE", "fr")]), "en");
        assert_eq!(of(&[("LANG", "ja_JP.UTF-8")]), "en");
        assert_eq!(of(&[]), "en");
    }

    #[test]
    fn texts() {
        for (i, (code, _, json)) in LANGUAGES.iter().enumerate().skip(1) {
            assert!(serde_json::from_str::<HashMap<String, String>>(json).is_ok(), "{code}");
            assert!(TEXTS[i].contains_key("Continue"), "{code}");
        }
        assert_eq!(tf("{a} and {b}{a}", &[("a", "{b}"), ("b", "2")]), "{b} and 2{b}"); // values are not looked into
    }
}
