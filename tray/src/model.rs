//! What the tray shows, worked out from limits.json and summary.json. No Windows code here,
//! so it is tested on any computer.

use crate::json::Value;

/// Colour bands, the same as the macOS menu bar and the status line: below 50% fine,
/// 50-75% watch, 75-90% close, 90% and over critical.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Band {
    Good,
    Warning,
    Serious,
    Critical,
}

impl Band {
    pub fn of(used: f64) -> Band {
        if used < 50.0 {
            Band::Good
        } else if used < 75.0 {
            Band::Warning
        } else if used < 90.0 {
            Band::Serious
        } else {
            Band::Critical
        }
    }

    /// Status colours (0xRRGGBB).
    pub fn fill(self) -> u32 {
        match self {
            Band::Good => 0x0aac23,
            Band::Warning => 0xfbb315,
            Band::Serious => 0xf18a59,
            Band::Critical => 0xdc3c3d,
        }
    }

    /// Text drawn on the fill: the darker of black and white for contrast at icon size.
    pub fn ink(self) -> u32 {
        match self {
            Band::Critical => 0xffffff,
            _ => 0x0b0b0b,
        }
    }

    pub fn word(self) -> &'static str {
        match self {
            Band::Good => "fine",
            Band::Warning => "watch",
            Band::Serious => "close",
            Band::Critical => "critical",
        }
    }
}

pub const NEUTRAL_FILL: u32 = 0x6e6e6e;
pub const NEUTRAL_INK: u32 = 0xffffff;

#[derive(Clone, Debug, PartialEq)]
pub struct Limit {
    pub five_hour: bool,
    pub used: f64,
    pub resets_at: i64,
}

#[derive(Clone, Debug, PartialEq, Default)]
pub struct State {
    pub limits: Vec<Limit>,
    pub updated_at: Option<i64>,
    pub cost: Option<f64>,
    pub projected: Option<f64>,
    /// The cost so far as a multiple of the plan's price (not the projection: that stays true early in a cycle).
    pub so_far: Option<f64>,
    pub plan: Option<String>,
    pub cycle: Option<String>,
    /// When the report was last written, if that was too long ago (the background job stopped).
    pub stale_since: Option<i64>,
    /// A newer release, found by the background job's daily check.
    pub update: Option<Update>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Update {
    pub version: String,
    /// The background job tried to install it ("updates": "auto") and that didn't work.
    pub failed: bool,
}

/// "1.2.3": three numbers of at most four digits. Anything else is ignored.
fn version_ok(v: &str) -> bool {
    let parts: Vec<&str> = v.split('.').collect();
    parts.len() == 3 && parts.iter().all(|p| (1..=4).contains(&p.len()) && p.bytes().all(|b| b.is_ascii_digit()))
}

const MAX_EPOCH: f64 = 1e11;
/// The background job rewrites the summary at least every 10 minutes.
pub const STALE_AFTER: i64 = 20 * 60;

/// Text from the files, made safe to show: no control characters, at most 40 characters.
pub fn clean(t: &str) -> String {
    t.chars().filter(|c| !c.is_control()).take(40).collect::<String>().trim().to_string()
}

pub fn state(limits: Option<&Value>, summary: Option<&Value>, now: i64) -> State {
    let mut s = State::default();
    if let Some(l) = limits {
        for (key, five_hour) in [("five_hour", true), ("seven_day", false)] {
            let w = l.get(key);
            let used = w.and_then(|w| w.get("used_percentage")).and_then(Value::num);
            let resets = w.and_then(|w| w.get("resets_at")).and_then(Value::num);
            if let (Some(used), Some(resets)) = (used, resets) {
                // A window whose reset time has passed is over: its figure no longer applies.
                if (0.0..=1000.0).contains(&used) && resets > now as f64 && resets < MAX_EPOCH {
                    s.limits.push(Limit { five_hour, used, resets_at: resets as i64 });
                }
            }
        }
        s.updated_at = l.get("updated_at").and_then(Value::num).filter(|v| *v > 0.0 && *v < MAX_EPOCH).map(|v| v as i64);
    }
    if let Some(m) = summary {
        let num = |k: &str| m.get(k).and_then(Value::num).filter(|v| (0.0..1e12).contains(v));
        s.cost = num("cost");
        s.projected = num("projected");
        // Newer summaries carry ratio_so_far; older ones only a projected "ratio", so work it out from the
        // cost and the plan's price, as `claude-api-cost statusline` does.
        let price = num("plan_usd").filter(|p| *p > 0.0);
        s.so_far = num("ratio_so_far").or_else(|| s.cost.zip(price).map(|(c, p)| c / p)).filter(|v| *v > 0.0);
        let text = |k: &str| m.get(k).and_then(Value::str).map(clean).filter(|t| !t.is_empty());
        s.plan = text("plan");
        s.cycle = text("cycle");
        s.stale_since = m.get("generated_at").and_then(Value::num).filter(|v| *v > 0.0 && *v < MAX_EPOCH)
            .map(|v| v as i64).filter(|g| now - g > STALE_AFTER);
        s.update = m.get("update").and_then(|u| {
            let version = u.get("version").and_then(Value::str).filter(|v| version_ok(v))?.to_string();
            Some(Update { version, failed: u.get("state").and_then(Value::str) == Some("failed") })
        });
    }
    s
}

fn update_text(u: &Update) -> String {
    if u.failed {
        format!("Updating to {} didn't work. Run: claude-api-cost update", u.version)
    } else {
        format!("Update available: {}. Run: claude-api-cost update", u.version)
    }
}

// ------------------------------------------------------------------ dates and numbers

/// A moment in the computer's local time.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Local {
    pub year: i32,
    pub month: u32, // 1-12
    pub day: u32,   // 1-31
    pub hour: u32,
    pub minute: u32,
}

const DAYS: [&str; 7] = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const MONTHS: [&str; 12] = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

fn days_from_civil(y: i32, m: u32, d: u32) -> i64 {
    let y = i64::from(if m <= 2 { y - 1 } else { y });
    let era = y.div_euclid(400);
    let yoe = y - era * 400;
    let m = i64::from(m);
    let doy = (153 * (if m > 2 { m - 3 } else { m + 9 }) + 2) / 5 + i64::from(d) - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146097 + doe - 719468
}

/// 0 = Sunday.
pub fn weekday(t: Local) -> usize {
    (days_from_civil(t.year, t.month, t.day) + 4).rem_euclid(7) as usize
}

/// UTC breakdown of a Unix time (used in tests, and if the local time zone can't be read).
pub fn utc(epoch: i64) -> Local {
    let days = epoch.div_euclid(86_400);
    let secs = epoch.rem_euclid(86_400);
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let month = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
    let year = (yoe + era * 400 + i64::from(month <= 2)) as i32;
    Local { year, month, day, hour: (secs / 3600) as u32, minute: (secs % 3600 / 60) as u32 }
}

fn same_day(a: Local, b: Local) -> bool {
    (a.year, a.month, a.day) == (b.year, b.month, b.day)
}

fn hm(t: Local) -> String {
    format!("{:02}:{:02}", t.hour, t.minute)
}

/// "14:00" today, otherwise "Thu 09:00".
pub fn reset_text(at: Local, now: Local) -> String {
    if same_day(at, now) {
        hm(at)
    } else {
        format!("{} {}", DAYS[weekday(at)], hm(at))
    }
}

/// "14:02" today, otherwise "27 Nov 14:02".
pub fn updated_text(at: Local, now: Local) -> String {
    if same_day(at, now) {
        hm(at)
    } else {
        format!("{} {} {}", at.day, MONTHS[(at.month as usize).clamp(1, 12) - 1], hm(at))
    }
}

/// US dollars with thousands separators: "$1,234.56".
pub fn dollars(v: f64, decimals: usize) -> String {
    let s = format!("{:.*}", decimals, v.max(0.0));
    let (int, frac) = s.split_once('.').map_or((s.as_str(), None), |(i, f)| (i, Some(f)));
    let mut grouped = String::new();
    for (i, c) in int.chars().enumerate() {
        if i > 0 && (int.len() - i) % 3 == 0 {
            grouped.push(',');
        }
        grouped.push(c);
    }
    match frac {
        Some(f) => format!("${grouped}.{f}"),
        None => format!("${grouped}"),
    }
}

/// A cost-to-price ratio, the same digits as the report and status line (cycles.fmt_times):
/// "0.04×", "0.2×", "2.5×", "1,339×".
pub fn times(ratio: f64) -> String {
    if ratio < 0.1 {
        format!("{ratio:.2}×")
    } else if ratio < 10.0 {
        format!("{ratio:.1}×")
    } else {
        let digits = format!("{ratio:.0}");
        let mut out = String::new();
        for (i, c) in digits.chars().enumerate() {
            if i > 0 && (digits.len() - i) % 3 == 0 {
                out.push(',');
            }
            out.push(c);
        }
        format!("{out}×")
    }
}

pub fn percent(used: f64) -> String {
    format!("{used:.0}%")
}

fn limit_name(l: &Limit) -> &'static str {
    if l.five_hour {
        "5-hour limit"
    } else {
        "Weekly limit"
    }
}

// ------------------------------------------------------------------ what is shown

/// The tray icon: a number on a status colour, plus (when both limits are known) a bar
/// underneath for the weekly limit.
#[derive(Clone, Debug, PartialEq)]
pub struct Icon {
    pub text: String,
    pub fill: u32,
    pub ink: u32,
    /// (fraction used, colour) of the weekly limit.
    pub meter: Option<(f64, u32)>,
}

fn icon_number(used: f64) -> String {
    if used >= 100.0 {
        "!".into()
    } else {
        format!("{}", used.floor().clamp(0.0, 99.0) as i64)
    }
}

pub fn icon(s: &State) -> Icon {
    let five = s.limits.iter().find(|l| l.five_hour);
    let week = s.limits.iter().find(|l| !l.five_hour);
    let main = five.or(week);
    match main {
        Some(m) => Icon {
            text: icon_number(m.used),
            fill: Band::of(m.used).fill(),
            ink: Band::of(m.used).ink(),
            meter: if five.is_some() {
                week.map(|w| ((w.used / 100.0).clamp(0.0, 1.0), Band::of(w.used).fill()))
            } else {
                None
            },
        },
        None => Icon { text: "–".into(), fill: NEUTRAL_FILL, ink: NEUTRAL_INK, meter: None },
    }
}

/// Hover text (also what screen readers announce). Windows allows 127 characters.
pub fn tooltip(s: &State, now: Local, local: &dyn Fn(i64) -> Local) -> String {
    let mut lines = vec!["Claude API Cost".to_string()];
    if s.limits.is_empty() {
        lines.push("Limits appear after your next Claude Code reply".into());
    }
    for l in &s.limits {
        let name = if l.five_hour { "5-hour" } else { "Weekly" };
        lines.push(format!("{name}: {} ({}), resets {}", percent(l.used), Band::of(l.used).word(),
                           reset_text(local(l.resets_at), now)));
    }
    if let Some(c) = s.cost {
        lines.push(format!("{} this cycle at API prices", dollars(c, 0)));
    }
    if let Some(g) = s.stale_since {
        lines.insert(1, format!("Not updated since {}", updated_text(local(g), now)));
    }
    if let Some(u) = &s.update {
        lines.push(format!("Update available: {}", u.version));
    }
    let mut out = String::new();
    for line in lines {
        let next = if out.is_empty() { line } else { format!("{out}\n{line}") };
        if next.encode_utf16().count() > 127 {
            break;
        }
        out = next;
    }
    out
}

#[derive(Clone, Debug, PartialEq)]
pub struct Line {
    pub text: String,
    pub band: Option<Band>,
    /// Shown in the normal text colour; other lines are secondary (greyed).
    pub primary: bool,
    pub separator_before: bool,
}

fn line(text: String, band: Option<Band>, primary: bool, separator_before: bool) -> Line {
    Line { text, band, primary, separator_before }
}

/// How the line that says the figures are old begins.
pub const STALE: &str = "Not updated";

/// The menu's information lines (the menu adds "Open Report" and "Quit" after them).
pub fn menu(s: &State, now: Local, local: &dyn Fn(i64) -> Local) -> Vec<Line> {
    let mut out = Vec::new();
    if s.limits.is_empty() {
        out.push(line("Usage limits appear after your next Claude Code reply".into(), None, false, false));
    }
    for l in &s.limits {
        out.push(line(format!("{}: {} used · resets {}", limit_name(l), percent(l.used),
                              reset_text(local(l.resets_at), now)), Some(Band::of(l.used)), true, false));
    }
    if let Some(u) = s.updated_at {
        out.push(line(format!("Updated {} from Claude Code", updated_text(local(u), now)), None, false, false));
    }
    if let Some(c) = s.cost {
        let cycle = s.cycle.as_ref().map(|c| format!(" ({c})")).unwrap_or_default();
        out.push(line(format!("This cycle at API prices: {}{cycle}", dollars(c, 2)), None, true, true));
        let mut more = Vec::new();
        if let Some(p) = s.projected {
            more.push(format!("Projected {}", dollars(p, 0)));
        }
        if let (Some(r), Some(plan)) = (s.so_far, &s.plan) {
            more.push(format!("{} your {plan} so far", times(r)));
        }
        if !more.is_empty() {
            out.push(line(more.join(" · "), None, false, false));
        }
    }
    if let Some(g) = s.stale_since {
        out.push(line(format!("{STALE} since {}. Run: claude-api-cost start", updated_text(local(g), now)),
                      None, true, true));
    }
    if let Some(u) = &s.update {
        out.push(line(update_text(u), None, true, true));
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::json::parse;

    const NOW: i64 = 1_764_424_800; // Sat 29 Nov 2025 14:00 UTC

    fn files() -> (Value, Value) {
        (parse(r#"{"five_hour": {"used_percentage": 17.4, "resets_at": 1764435600},
                   "seven_day": {"used_percentage": 91, "resets_at": 1764849600}, "updated_at": 1764424680}"#).unwrap(),
         parse(r#"{"cost": 1234.567, "projected": 2500.4, "ratio": null, "ratio_so_far": 12.35, "plan_usd": 100, "plan": "Claude Max",
                   "cycle": "1 – 30 Nov 2025", "generated_at": 1764424700}"#).unwrap())
    }

    #[test]
    fn says_when_the_background_job_has_stopped() {
        let (l, m) = files();
        assert_eq!(state(Some(&l), Some(&m), NOW).stale_since, None); // 100 s old: fine
        let later = 1_764_424_700 + STALE_AFTER + 60;
        let s = state(None, Some(&m), later);
        assert_eq!(s.stale_since, Some(1_764_424_700));
        let lines = menu(&s, utc(later), &utc);
        assert_eq!(lines.last().unwrap().text, "Not updated since 13:58. Run: claude-api-cost start");
        assert!(tooltip(&s, utc(later), &utc).contains("Not updated since 13:58"));
    }

    #[test]
    fn bands_match_the_menu_bar_and_status_line() {
        assert_eq!([0.0, 49.9, 50.0, 74.9, 75.0, 89.9, 90.0, 120.0].map(Band::of),
                   [Band::Good, Band::Good, Band::Warning, Band::Warning, Band::Serious, Band::Serious,
                    Band::Critical, Band::Critical]);
    }

    #[test]
    fn dates() {
        let t = utc(NOW);
        assert_eq!(t, Local { year: 2025, month: 11, day: 29, hour: 14, minute: 0 });
        assert_eq!(DAYS[weekday(t)], "Sat");
        assert_eq!(utc(0), Local { year: 1970, month: 1, day: 1, hour: 0, minute: 0 });
        assert_eq!(utc(951_782_400), Local { year: 2000, month: 2, day: 29, hour: 0, minute: 0 });
        assert_eq!(reset_text(utc(1_764_435_600), t), "17:00");
        assert_eq!(reset_text(utc(1_764_849_600), t), "Thu 12:00");
        assert_eq!(updated_text(utc(NOW - 86_400), t), "28 Nov 14:00");
    }

    #[test]
    fn money() {
        assert_eq!(dollars(1234.567, 2), "$1,234.57");
        assert_eq!(dollars(999.4, 0), "$999");
        assert_eq!(dollars(1_234_567.0, 0), "$1,234,567");
        assert_eq!(dollars(0.0, 2), "$0.00");
    }

    #[test]
    fn shows_both_limits_coloured() {
        let (l, m) = files();
        let s = state(Some(&l), Some(&m), NOW);
        assert_eq!(s.limits.len(), 2);
        let i = icon(&s);
        assert_eq!(i, Icon { text: "17".into(), fill: Band::Good.fill(), ink: Band::Good.ink(),
                             meter: Some((0.91, Band::Critical.fill())) });
        let lines = menu(&s, utc(NOW), &utc);
        let texts: Vec<&str> = lines.iter().map(|l| l.text.as_str()).collect();
        assert_eq!(texts, ["5-hour limit: 17% used · resets 17:00", "Weekly limit: 91% used · resets Thu 12:00",
                           "Updated 13:58 from Claude Code", "This cycle at API prices: $1,234.57 (1 – 30 Nov 2025)",
                           "Projected $2,500 · 12× your Claude Max so far"]);
        assert_eq!(lines[1].band, Some(Band::Critical));
        assert!(lines[3].separator_before && lines[3].primary && !lines[2].primary);
        let tip = tooltip(&s, utc(NOW), &utc);
        assert_eq!(tip, "Claude API Cost\n5-hour: 17% (fine), resets 17:00\nWeekly: 91% (critical), resets Thu 12:00\n$1,235 this cycle at API prices");
        assert!(tip.encode_utf16().count() <= 127);
    }

    #[test]
    fn expired_or_missing_limits() {
        let (l, m) = files();
        let later = 1_764_440_000; // after the 5-hour reset, before the weekly one
        let s = state(Some(&l), Some(&m), later);
        assert_eq!(s.limits.len(), 1);
        assert_eq!(icon(&s), Icon { text: "91".into(), fill: Band::Critical.fill(), ink: 0xffffff, meter: None });
        let s = state(None, Some(&m), NOW);
        assert_eq!(icon(&s).text, "–");
        assert_eq!(menu(&s, utc(NOW), &utc)[0].text, "Usage limits appear after your next Claude Code reply");
        assert_eq!(state(None, None, NOW), State::default());
    }

    #[test]
    fn times_has_the_same_digits_as_the_report() {
        let got = [0.0, 0.04, 0.0949, 0.1, 0.25, 2.54, 9.96, 10.0, 12.4, 999.5, 1339.0, 1_234_567.0].map(times);
        assert_eq!(got, ["0.00×", "0.04×", "0.09×", "0.1×", "0.2×", "2.5×", "10.0×", "10×", "12×", "1,000×",
                         "1,339×", "1,234,567×"]);
    }

    #[test]
    fn the_plan_ratio_is_the_cost_so_far_with_fallbacks() {
        let so_far = |json: &str| state(None, Some(&parse(json).unwrap()), NOW).so_far;
        // The summary's own figure wins, even when the projected ratio is missing (null).
        assert_eq!(so_far(r#"{"cost": 50, "ratio": null, "ratio_so_far": 2.5, "plan_usd": 20}"#), Some(2.5));
        // An older summary has no ratio_so_far: cost / plan price, not the projection.
        assert_eq!(so_far(r#"{"cost": 50, "ratio": 99, "plan_usd": 20}"#), Some(2.5));
        // Nothing to divide by, or nothing spent: no ratio.
        assert_eq!(so_far(r#"{"cost": 50, "ratio": 99}"#), None);
        assert_eq!(so_far(r#"{"cost": 50, "plan_usd": 0}"#), None);
        assert_eq!(so_far(r#"{"cost": 0, "plan_usd": 20}"#), None);
        // A nonsense figure is ignored in favour of the fallback.
        assert_eq!(so_far(r#"{"cost": 5, "ratio_so_far": -1, "plan_usd": 20}"#), Some(0.25));
        let m = parse(r#"{"cost": 50, "ratio_so_far": 2.54, "plan": "Pro"}"#).unwrap();
        let lines = menu(&state(None, Some(&m), NOW), utc(NOW), &utc);
        assert_eq!(lines.last().unwrap().text, "2.5× your Pro so far");
    }

    #[test]
    fn icon_number_never_shows_three_digits() {
        assert_eq!(icon_number(99.7), "99");
        assert_eq!(icon_number(100.0), "!");
        assert_eq!(icon_number(0.2), "0");
    }

    #[test]
    fn untrusted_text_and_numbers_are_contained() {
        let l = parse(r#"{"five_hour": {"used_percentage": -5, "resets_at": 1764435600},
                          "seven_day": {"used_percentage": "50", "resets_at": 1764849600}}"#).unwrap();
        let m = parse(r#"{"cost": -1, "plan": "\u001b[31mEvil\u0007 plan that is far too long to be shown in a menu",
                          "cycle": "   "}"#).unwrap();
        let s = state(Some(&l), Some(&m), NOW);
        assert!(s.limits.is_empty());
        assert_eq!(s.cost, None);
        assert_eq!(s.plan.as_deref(), Some("[31mEvil plan that is far too long to be"));
        assert_eq!(s.cycle, None);
    }

    #[test]
    fn a_newer_release_is_shown_in_the_menu() {
        let (l, _) = files();
        let m = parse(r#"{"cost": 10, "generated_at": 1764424700, "update": {"version": "0.7.1", "state": "available"}}"#).unwrap();
        let s = state(Some(&l), Some(&m), NOW);
        assert_eq!(s.update, Some(Update { version: "0.7.1".into(), failed: false }));
        let now = Local { year: 2025, month: 11, day: 29, hour: 14, minute: 0 };
        let lines = menu(&s, now, &|_| now);
        let last = lines.last().unwrap();
        assert_eq!(last.text, "Update available: 0.7.1. Run: claude-api-cost update");
        assert!(last.primary && last.separator_before);
        // The tooltip's last and least important line: shown when it fits in Windows' 127 characters.
        assert!(tooltip(&state(None, Some(&m), NOW), now, &|_| now).ends_with("Update available: 0.7.1"));
        let m = parse(r#"{"update": {"version": "0.7.1", "state": "failed"}}"#).unwrap();
        assert_eq!(menu(&state(None, Some(&m), NOW), now, &|_| now).last().unwrap().text,
                   "Updating to 0.7.1 didn't work. Run: claude-api-cost update");
    }

    #[test]
    fn an_odd_update_version_is_ignored() {
        for v in [r#""0.7""#, r#""1.2.3.4""#, r#""1.2.x""#, r#""12345.0.0""#, r#""\u001b[31m1.2.3""#, "7", r#""""#] {
            let m = parse(&format!(r#"{{"update": {{"version": {v}}}}}"#)).unwrap();
            assert_eq!(state(None, Some(&m), NOW).update, None, "{v}");
        }
    }
}
