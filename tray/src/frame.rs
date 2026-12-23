//! What the sandboxed reader sends to the helper that draws the icon: only display text, in a
//! small line format the helper checks strictly. Anything unexpected and the whole update is
//! dropped. Colours are never sent, only the band, which the helper turns into its own colours.

use crate::model::{Band, Icon, Line};
use crate::report::{self, Report};

pub const MAX_FRAME: usize = 8 * 1024;
const MAX_TEXT: usize = 120;
const MAX_TIP_LINES: usize = 6;
const MAX_LINES: usize = 12;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Tone {
    Band(Band),
    Neutral,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Display {
    pub icon_text: String,
    pub icon_tone: Tone,
    /// Weekly bar: (permille used, band).
    pub meter: Option<(u32, Band)>,
    pub tip: Vec<String>,
    pub lines: Vec<Line>,
}

/// One update from the reader: the icon and menu's text, or the report.
#[derive(Clone, Debug, PartialEq)]
pub enum Update {
    Display(Display),
    Report(Report),
}

fn band_code(b: Band) -> char {
    match b {
        Band::Good => 'g',
        Band::Warning => 'w',
        Band::Serious => 's',
        Band::Critical => 'c',
    }
}

fn band_of(code: &str) -> Option<Band> {
    Some(match code {
        "g" => Band::Good,
        "w" => Band::Warning,
        "s" => Band::Serious,
        "c" => Band::Critical,
        _ => return None,
    })
}

fn tone_of(fill: u32) -> Tone {
    [Band::Good, Band::Warning, Band::Serious, Band::Critical]
        .into_iter()
        .find(|b| b.fill() == fill)
        .map_or(Tone::Neutral, Tone::Band)
}

fn safe(text: &str) -> String {
    text.chars().filter(|c| !c.is_control()).take(MAX_TEXT).collect()
}

/// Reader side.
pub fn encode(icon: &Icon, tip: &str, lines: &[Line]) -> Vec<u8> {
    let mut out = String::from("v1\n");
    let tone = match tone_of(icon.fill) {
        Tone::Band(b) => band_code(b),
        Tone::Neutral => 'n',
    };
    out.push_str(&format!("icon {} {tone}", safe(&icon.text)));
    if let Some((frac, colour)) = icon.meter {
        if let Tone::Band(b) = tone_of(colour) {
            out.push_str(&format!(" {} {}", (frac.clamp(0.0, 1.0) * 1000.0).round() as u32, band_code(b)));
        }
    }
    out.push('\n');
    for t in tip.lines().take(MAX_TIP_LINES) {
        out.push_str(&format!("tip {}\n", safe(t)));
    }
    for l in lines.iter().take(MAX_LINES) {
        let band = l.band.map_or('-', band_code);
        out.push_str(&format!("line {band} {} {} {}\n", u8::from(l.primary), u8::from(l.separator_before), safe(&l.text)));
    }
    let mut bytes = out.into_bytes();
    bytes.truncate(MAX_FRAME);
    bytes
}

fn icon_text_ok(t: &str) -> bool {
    t == "!" || t == "–" || (!t.is_empty() && t.len() <= 2 && t.bytes().all(|b| b.is_ascii_digit()))
}

fn text_ok(t: &str) -> bool {
    t.chars().count() <= MAX_TEXT && !t.chars().any(char::is_control)
}

/// Helper side: None unless the frame is exactly what a reader would send.
pub fn decode(bytes: &[u8]) -> Option<Display> {
    if bytes.len() > MAX_FRAME {
        return None;
    }
    let text = std::str::from_utf8(bytes).ok()?;
    let mut rows = text.split('\n');
    if rows.next()? != "v1" {
        return None;
    }
    let mut icon = None;
    let (mut tip, mut lines) = (Vec::new(), Vec::new());
    for row in rows {
        if row.is_empty() {
            continue;
        }
        let (kind, rest) = row.split_once(' ')?;
        match kind {
            "icon" if icon.is_none() => {
                let p: Vec<&str> = rest.split(' ').collect();
                if !(p.len() == 2 || p.len() == 4) || !icon_text_ok(p[0]) {
                    return None;
                }
                let tone = if p[1] == "n" { Tone::Neutral } else { Tone::Band(band_of(p[1])?) };
                let meter = if p.len() == 4 {
                    let permille: u32 = p[2].parse().ok().filter(|v| *v <= 1000 && p[2].len() <= 4)?;
                    Some((permille, band_of(p[3])?))
                } else {
                    None
                };
                icon = Some((p[0].to_string(), tone, meter));
            }
            "tip" if tip.len() < MAX_TIP_LINES && text_ok(rest) => tip.push(rest.to_string()),
            "line" if lines.len() < MAX_LINES => {
                let mut p = rest.splitn(4, ' ');
                let band = match p.next()? {
                    "-" => None,
                    c => Some(band_of(c)?),
                };
                let flag = |v: Option<&str>| match v {
                    Some("0") => Some(false),
                    Some("1") => Some(true),
                    _ => None,
                };
                let primary = flag(p.next())?;
                let separator_before = flag(p.next())?;
                let t = p.next()?;
                if !text_ok(t) || t.is_empty() {
                    return None;
                }
                lines.push(Line { text: t.to_string(), band, primary, separator_before });
            }
            _ => return None,
        }
    }
    let (icon_text, icon_tone, meter) = icon?;
    let tip_len: usize = tip.iter().map(|t| t.encode_utf16().count() + 1).sum();
    if tip_len > 128 {
        return None;
    }
    Some(Display { icon_text, icon_tone, meter, tip, lines })
}

/// Helper side: pass on each frame a reader sends. `read` fills a buffer completely from the
/// pipe, or says false when the pipe ended or failed. Returns when the reader has stopped or
/// broken the framing (a length over the limit, or a frame cut short): the stream can't be
/// trusted after that. A frame that is complete but has invalid content is just skipped, so
/// the previous display stays up; one bad update doesn't cost the reader its restart budget.
pub fn relay(mut read: impl FnMut(&mut [u8]) -> bool, mut show: impl FnMut(Update)) {
    loop {
        let mut len = [0u8; 4];
        if !read(&mut len) {
            return;
        }
        let n = u32::from_le_bytes(len) as usize;
        if n > report::MAX_REPORT {
            return;
        }
        let mut buf = vec![0u8; n];
        if !read(&mut buf) {
            return;
        }
        let update = if report::is_report(&buf) { report::decode(&buf).map(Update::Report) } else { decode(&buf).map(Update::Display) };
        if let Some(u) = update {
            show(u);
        }
    }
}

impl Display {
    pub fn icon(&self) -> Icon {
        let (fill, ink) = match self.icon_tone {
            Tone::Band(b) => (b.fill(), b.ink()),
            Tone::Neutral => (crate::model::NEUTRAL_FILL, crate::model::NEUTRAL_INK),
        };
        Icon { text: self.icon_text.clone(), fill, ink,
               meter: self.meter.map(|(p, b)| (f64::from(p) / 1000.0, b.fill())) }
    }

    pub fn tooltip(&self) -> String {
        self.tip.join("\n")
    }

    /// Shown before the reader has sent anything (or if it stopped).
    pub fn waiting(note: &str) -> Display {
        Display { icon_text: "–".into(), icon_tone: Tone::Neutral, meter: None,
                  tip: vec!["Claude API Cost".into(), note.into()],
                  lines: vec![Line { text: note.into(), band: None, primary: false, separator_before: false }] }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::json::parse;
    use crate::model::{self, utc};

    fn sample() -> (Icon, String, Vec<Line>) {
        let l = parse(r#"{"five_hour": {"used_percentage": 17.4, "resets_at": 1764435600},
                          "seven_day": {"used_percentage": 91, "resets_at": 1764849600}, "updated_at": 1764424680}"#).unwrap();
        let m = parse(r#"{"cost": 1234.5, "projected": 2500, "ratio": 12, "plan": "Claude Max & co",
                          "cycle": "1 – 30 Nov 2025"}"#).unwrap();
        let s = model::state(Some(&l), Some(&m), 1_764_424_800);
        let now = utc(1_764_424_800);
        (model::icon(&s), model::tooltip(&s, now, &utc), model::menu(&s, now, &utc))
    }

    #[test]
    fn round_trip() {
        let (icon, tip, lines) = sample();
        let d = decode(&encode(&icon, &tip, &lines)).unwrap();
        assert_eq!(d.icon(), icon);
        assert_eq!(d.tooltip(), tip);
        assert_eq!(d.lines, lines);
    }

    #[test]
    fn helper_rejects_anything_unexpected() {
        let (icon, tip, lines) = sample();
        let good = String::from_utf8(encode(&icon, &tip, &lines)).unwrap();
        let bad = [
            good.replacen("v1", "v2", 1),
            good.replacen("icon 17 g", "icon 170 g", 1),
            good.replacen("icon 17 g", "icon ab g", 1),
            good.replacen("icon 17 g", "icon 17 x", 1),
            good.replacen("icon 17 g 910 c", "icon 17 g 1001 c", 1),
            good.replacen("line c 1 0", "line c 2 0", 1),
            good.replacen("tip ", "tip \u{1b}[31m", 1),
            good.clone() + "icon 5 g\n",
            good.clone() + "exec calc.exe\n",
            good.clone() + &format!("line - 0 0 {}\n", "x".repeat(121)),
            good.clone() + &"tip a\n".repeat(7),
            String::from("v1\ntip no icon\n"),
        ];
        for b in bad {
            assert_eq!(decode(b.as_bytes()), None, "{b:?}");
        }
        assert_eq!(decode(&vec![b'a'; MAX_FRAME + 1]), None);
        assert_eq!(decode(&[0xff, 0xfe]), None);
    }

    /// The pipe as `relay` sees it: frames laid end to end, read a buffer at a time.
    fn run_relay(stream: &[u8]) -> Vec<Display> {
        let (mut at, mut shown) = (0, Vec::new());
        relay(
            |buf| {
                let Some(src) = stream.get(at..at + buf.len()) else { return false };
                buf.copy_from_slice(src);
                at += buf.len();
                true
            },
            |u| match u {
                Update::Display(d) => shown.push(d),
                Update::Report(_) => panic!("no report was sent"),
            },
        );
        shown
    }

    fn framed(payload: &[u8]) -> Vec<u8> {
        let mut v = (payload.len() as u32).to_le_bytes().to_vec();
        v.extend_from_slice(payload);
        v
    }

    #[test]
    fn one_bad_frame_is_skipped_and_the_next_still_shows() {
        let (icon, tip, lines) = sample();
        let good = encode(&icon, &tip, &lines);
        let other = Display::waiting("Starting…");
        let other = encode(&other.icon(), &other.tooltip(), &other.lines);
        let mut stream = framed(&good);
        stream.extend(framed(b"v9\nnonsense")); // complete, but not valid content
        stream.extend(framed(&[0xff, 0xfe])); // not even text
        stream.extend(framed(b"")); // empty
        stream.extend(framed(&other));
        let shown = run_relay(&stream);
        assert_eq!(shown.len(), 2, "both valid frames shown, the bad ones skipped");
        assert_eq!(shown[0].icon(), icon);
        assert_eq!(shown[1].icon_text, "–");
    }

    #[test]
    fn broken_framing_ends_the_relay() {
        let (icon, tip, lines) = sample();
        let good = encode(&icon, &tip, &lines);
        // A length over the limit: stop there, even though a valid frame follows.
        let mut stream = framed(&good);
        stream.extend_from_slice(&((report::MAX_REPORT as u32) + 1).to_le_bytes());
        stream.extend(framed(&good));
        assert_eq!(run_relay(&stream).len(), 1);
        // A frame cut short, or a cut-short length, ends it too.
        let mut stream = framed(&good);
        stream.extend_from_slice(&framed(&good)[..10]);
        assert_eq!(run_relay(&stream).len(), 1);
        assert_eq!(run_relay(&[1, 0]).len(), 0);
        assert_eq!(run_relay(&[]).len(), 0);
        // The largest allowed length is accepted as framing (its content is judged separately).
        let mut stream = (report::MAX_REPORT as u32).to_le_bytes().to_vec();
        stream.extend(vec![b'a'; report::MAX_REPORT]);
        stream.extend(framed(&good));
        assert_eq!(run_relay(&stream).len(), 1);
    }

    #[test]
    fn reports_and_display_text_share_the_pipe() {
        let (icon, tip, lines) = sample();
        let sent = report::tests::sample();
        let mut stream = framed(&encode(&icon, &tip, &lines));
        stream.extend(framed(&report::encode(&sent)));
        stream.extend(framed(b"r1\nnonsense")); // skipped, like any invalid content
        stream.extend(framed(&encode(&icon, &tip, &lines)));
        let (mut at, mut got) = (0, Vec::new());
        relay(|buf| {
            let Some(src) = stream.get(at..at + buf.len()) else { return false };
            buf.copy_from_slice(src);
            at += buf.len();
            true
        }, |u| got.push(u));
        assert_eq!(got.len(), 3);
        assert_eq!(got[1], Update::Report(sent));
    }

    #[test]
    fn waiting_display_is_valid() {
        let w = Display::waiting("Starting…");
        assert_eq!(decode(&encode(&w.icon(), &w.tooltip(), &w.lines)), Some(w));
    }
}
