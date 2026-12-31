/// Format a NUL-delimited argument vector for display. Keep the raw
/// argument vector out of both returned snapshots and the sampling history.
pub fn safe_command(bytes: &[u8]) -> String {
    use regex::Regex;
    use std::sync::LazyLock;
    static SENSITIVE: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(
        r"(?i)pass(word|wd|phrase)?$|token|secret|credential|authoriz|auth$|api.?key|private.?key|access.?key|cookie|bearer|session.?id|client.?key"
    ).unwrap()
    });
    static CREDENTIAL: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"\b(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-|eyJ)[A-Za-z0-9._-]{12,}").unwrap()
    });
    fn interpreter(s: &str) -> bool {
        let name = s
            .rsplit(['/', '\\'])
            .next()
            .unwrap_or_default()
            .trim_end_matches(".exe");
        matches!(
            name,
            "sh" | "bash"
                | "zsh"
                | "dash"
                | "ksh"
                | "fish"
                | "node"
                | "perl"
                | "ruby"
                | "pwsh"
                | "powershell"
        ) || name.starts_with("python")
    }
    if bytes.is_empty() {
        return "—".into();
    }
    const LIMIT: usize = 131072;
    let mut result = String::with_capacity(bytes.len().min(4096));
    let part = &bytes[..LIMIT.min(bytes.len())];
    let mut hide = false;
    let mut script = false;
    for (i, raw) in part
        .strip_suffix(&[0])
        .unwrap_or(part)
        .split(|b| *b == 0)
        .enumerate()
    {
        let original = String::from_utf8_lossy(raw);
        let mut arg = original.as_ref();
        let mut named = String::new();
        if hide {
            hide = false;
            arg = "[hidden]";
        } else {
            let (name, assignment) = match arg.split_once('=') {
                Some((n, _)) => (n, true),
                None => (arg, false),
            };
            if script
                && (matches!(name, "-e" | "--eval" | "--command" | "-Command")
                    || name
                        .strip_prefix('-')
                        .and_then(|s| s.strip_suffix('c'))
                        .is_some_and(|s| s.bytes().all(|c| c.is_ascii_alphabetic())))
            {
                result.push(' ');
                result.push_str(name);
                result.push_str(" '[script hidden]'");
                break;
            }
            if arg.contains("://") && (arg.contains('@') || arg.contains('?')) {
                arg = "[URL hidden]";
            } else if CREDENTIAL.is_match(arg) {
                arg = "[hidden]";
            } else if (name.starts_with('-') || assignment) && SENSITIVE.is_match(name) {
                hide = !assignment;
                named.push_str(name);
                if assignment {
                    named.push_str("=[hidden]")
                }
                arg = &named;
            } else if (arg.contains(':') || arg.contains(' ')) && SENSITIVE.is_match(arg) {
                arg = "[hidden]";
            }
            script |= interpreter(arg);
        }
        if i > 0 {
            result.push(' ')
        }
        if !arg.is_empty()
            && arg
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"_@%+=:,./-".contains(&b))
        {
            result.push_str(arg);
        } else {
            result.push('\'');
            for c in arg.chars() {
                match c {
                    '\'' => result.push_str("'\"'\"'"),
                    c if c.is_control() => result.push(' '),
                    c => result.push(c),
                }
            }
            result.push('\'');
        }
    }
    if bytes.len() > LIMIT {
        result.push('…')
    }
    result
}
