//! The report's content: read from report.json inside the sandbox, sent to the helper as display
//! text, and checked strictly there. No Windows code here, so it is tested on any computer.
//!
//! On the pipe each line is a kind and its fields, separated by tabs. Control characters are taken
//! out of every text first, so a text can never start a new field or line.

use crate::json::Value;

/// The largest report.json accepted (dashboard.MAX_DOCUMENT), and the largest report on the pipe.
pub const MAX_REPORT: usize = 500_000;
const HEADER: &str = "r1";
const VERSION: f64 = 1.0; // dashboard.DOCUMENT_VERSION
const MAX_TEXT: usize = 300;
const MAX_ROWS: usize = 100;
const MAX_CYCLES: usize = 12;
const MAX_COLUMNS: usize = 10;
/// Fractions are sent as whole ten-thousandths.
const WHOLE: f64 = 10_000.0;

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Report {
    pub title: String,
    pub sub: String,
    pub hero: [String; 3], // label, value, line below
    pub hero_notes: Vec<String>,
    pub tiles: Vec<[String; 3]>, // label, value, caption
    pub cycles: Vec<Cycle>,
    pub footer: Vec<String>,
    pub warnings: Vec<String>,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Cycle {
    pub title: String,
    pub badge: String,
    pub sub: String,
    pub empty: String,
    pub chart: String,
    pub axis: Vec<(String, u32)>,
    pub bars: Vec<Bar>,
    /// The daily figures, then the other tables.
    pub tables: Vec<Table>,
    pub warnings: Vec<String>,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Bar {
    pub height: u32,
    pub today: bool,
    pub tip: String,
    pub peak: String,
    pub tick: String,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Table {
    pub title: String,
    pub columns: Vec<String>,
    pub rows: Vec<Row>,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Row {
    pub cells: Vec<String>,
    pub share: Option<u32>,
    pub flags: Vec<String>,
}

fn clean(t: &str) -> String {
    t.chars().filter(|c| !c.is_control()).take(MAX_TEXT).collect()
}

// ------------------------------------------------------------------ report.json (in the sandbox)

fn text(v: &Value, key: &str) -> Option<String> {
    v.get(key)?.str().map(clean)
}

fn optional(v: &Value, key: &str) -> String {
    text(v, key).unwrap_or_default()
}

fn list<'a>(v: &'a Value, key: &str, max: usize) -> Option<&'a [Value]> {
    match v.get(key)? {
        Value::Arr(a) if a.len() <= max => Some(a),
        _ => None,
    }
}

fn texts(v: &Value, key: &str, max: usize) -> Option<Vec<String>> {
    list(v, key, max)?.iter().map(|t| t.str().map(clean)).collect()
}

fn fraction(v: &Value, key: &str) -> Option<u32> {
    v.get(key)?.num().map(|n| (n.clamp(0.0, 1.0) * WHOLE).round() as u32)
}

fn three(v: &Value, keys: [&str; 3]) -> Option<[String; 3]> {
    Some([text(v, keys[0])?, text(v, keys[1])?, text(v, keys[2])?])
}

fn table(v: &Value) -> Option<Table> {
    let columns = texts(v, "columns", MAX_COLUMNS)?;
    let rows = list(v, "rows", MAX_ROWS)?.iter().map(|r| {
        let row = match r {
            Value::Arr(a) => Row { cells: a.iter().map(|t| t.str().map(clean)).collect::<Option<_>>()?, ..Row::default() },
            _ => Row {
                cells: texts(r, "cells", MAX_COLUMNS)?,
                share: fraction(r, "share"),
                flags: if r.get("flags").is_some() { texts(r, "flags", 4)? } else { Vec::new() },
            },
        };
        (row.cells.len() == columns.len()).then_some(row)
    }).collect::<Option<_>>()?;
    (!columns.is_empty()).then_some(Table { title: text(v, "title")?, columns, rows })
}

fn cycle(v: &Value) -> Option<Cycle> {
    let chart = v.get("chart")?;
    let mut tables = vec![table(chart.get("table")?)?];
    for t in list(v, "tables", 4)? {
        tables.push(table(t)?);
    }
    Some(Cycle {
        title: text(v, "title")?,
        badge: text(v, "badge")?,
        sub: text(v, "sub")?,
        empty: text(v, "empty")?,
        chart: text(chart, "title")?,
        axis: list(chart, "axis", 12)?.iter().map(|a| Some((text(a, "text")?, fraction(a, "at")?))).collect::<Option<_>>()?,
        bars: list(chart, "bars", 40)?.iter().map(|b| {
            Some(Bar { height: fraction(b, "h")?, today: b.get("today") == Some(&Value::Bool(true)), tip: text(b, "tip")?,
                       peak: optional(b, "peak"), tick: optional(b, "tick") })
        }).collect::<Option<_>>()?,
        tables,
        warnings: texts(v, "warnings", MAX_ROWS)?,
    })
}

/// None unless it is a report this version understands.
pub fn from_json(v: &Value) -> Option<Report> {
    if v.get("version")?.num() != Some(VERSION) {
        return None;
    }
    let hero = v.get("hero")?;
    Some(Report {
        title: text(v, "title")?,
        sub: text(v, "sub")?,
        hero: three(hero, ["label", "value", "sub"])?,
        hero_notes: texts(hero, "notes", 8)?,
        tiles: list(v, "tiles", 8)?.iter().map(|t| three(t, ["label", "value", "caption"])).collect::<Option<_>>()?,
        cycles: list(v, "cycles", MAX_CYCLES)?.iter().map(cycle).collect::<Option<_>>()?,
        footer: texts(v, "footer", 8)?,
        warnings: texts(v, "warnings", MAX_ROWS)?,
    })
}

// ------------------------------------------------------------------ on the pipe

/// Reader side.
pub fn encode(r: &Report) -> Vec<u8> {
    let mut out = String::from(HEADER);
    let mut put = |kind: &str, fields: &[&str]| {
        out.push('\n');
        out.push_str(kind);
        for f in fields {
            out.push('\t');
            out.push_str(f);
        }
    };
    put("title", &[&r.title, &r.sub]);
    put("hero", &r.hero.each_ref().map(String::as_str));
    r.hero_notes.iter().for_each(|n| put("heronote", &[n]));
    r.tiles.iter().for_each(|t| put("tile", &t.each_ref().map(String::as_str)));
    for c in &r.cycles {
        put("cycle", &[&c.title, &c.badge, &c.sub, &c.empty, &c.chart]);
        c.axis.iter().for_each(|(t, at)| put("axis", &[&at.to_string(), t]));
        for b in &c.bars {
            put("bar", &[&b.height.to_string(), if b.today { "1" } else { "0" }, &b.tip, &b.peak, &b.tick]);
        }
        for t in &c.tables {
            let columns: Vec<&str> = std::iter::once(&t.title).chain(&t.columns).map(String::as_str).collect();
            put("table", &columns);
            for row in &t.rows {
                let share = row.share.map_or("-".to_string(), |s| s.to_string());
                let cells: Vec<&str> = std::iter::once(share.as_str()).chain(row.cells.iter().map(String::as_str)).collect();
                put("row", &cells);
                row.flags.iter().for_each(|f| put("flag", &[f]));
            }
        }
        c.warnings.iter().for_each(|w| put("cyclewarning", &[w]));
    }
    r.footer.iter().for_each(|f| put("footer", &[f]));
    r.warnings.iter().for_each(|w| put("warning", &[w]));
    out.into_bytes()
}

/// Whether a frame is a report (rather than the icon's display text).
pub fn is_report(bytes: &[u8]) -> bool {
    bytes.starts_with(b"r1\n")
}

fn whole(t: &str) -> Option<u32> {
    if t.is_empty() || t.len() > 5 || !t.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    t.parse().ok().filter(|v| f64::from(*v) <= WHOLE)
}

fn push<T>(list: &mut Vec<T>, item: T, max: usize) -> Option<()> {
    (list.len() < max).then(|| list.push(item))
}

/// Helper side: None unless every line is exactly what a reader would send.
pub fn decode(bytes: &[u8]) -> Option<Report> {
    if bytes.len() > MAX_REPORT {
        return None;
    }
    let mut lines = std::str::from_utf8(bytes).ok()?.split('\n');
    if lines.next()? != HEADER {
        return None;
    }
    let mut r = Report::default();
    let (mut titled, mut hero) = (false, false);
    for line in lines {
        let mut f = line.split('\t');
        let kind = f.next()?;
        let f: Vec<&str> = f.collect();
        if f.iter().any(|t| t.chars().any(char::is_control) || t.chars().count() > MAX_TEXT) {
            return None;
        }
        let own = |t: &&str| t.to_string();
        match (kind, f.as_slice()) {
            ("title", [t, s]) if !titled => {
                (r.title, r.sub, titled) = (own(t), own(s), true);
            }
            ("hero", [a, b, c]) if !hero => {
                (r.hero, hero) = ([own(a), own(b), own(c)], true);
            }
            ("heronote", [t]) => push(&mut r.hero_notes, own(t), 8)?,
            ("tile", [a, b, c]) => push(&mut r.tiles, [own(a), own(b), own(c)], 8)?,
            ("cycle", [title, badge, sub, empty, chart]) => {
                let c = Cycle { title: own(title), badge: own(badge), sub: own(sub), empty: own(empty), chart: own(chart), ..Cycle::default() };
                push(&mut r.cycles, c, MAX_CYCLES)?;
            }
            ("axis", [at, t]) => push(&mut r.cycles.last_mut()?.axis, (own(t), whole(at)?), 12)?,
            ("bar", [h, today @ ("0" | "1"), tip, peak, tick]) => {
                let bar = Bar { height: whole(h)?, today: *today == "1", tip: own(tip), peak: own(peak), tick: own(tick) };
                push(&mut r.cycles.last_mut()?.bars, bar, 40)?;
            }
            ("table", [title, columns @ ..]) if (1..=MAX_COLUMNS).contains(&columns.len()) => {
                let t = Table { title: own(title), columns: columns.iter().map(own).collect(), rows: Vec::new() };
                push(&mut r.cycles.last_mut()?.tables, t, 5)?;
            }
            ("row", [share, cells @ ..]) => {
                let t = r.cycles.last_mut()?.tables.last_mut()?;
                if cells.len() != t.columns.len() {
                    return None;
                }
                let share = if *share == "-" { None } else { Some(whole(share)?) };
                push(&mut t.rows, Row { cells: cells.iter().map(own).collect(), share, flags: Vec::new() }, MAX_ROWS)?;
            }
            ("flag", [t]) => push(&mut r.cycles.last_mut()?.tables.last_mut()?.rows.last_mut()?.flags, own(t), 4)?,
            ("cyclewarning", [t]) => push(&mut r.cycles.last_mut()?.warnings, own(t), MAX_ROWS)?,
            ("footer", [t]) => push(&mut r.footer, own(t), 8)?,
            ("warning", [t]) => push(&mut r.warnings, own(t), MAX_ROWS)?,
            _ => return None,
        }
    }
    (titled && hero && r.cycles.iter().all(|c| !c.tables.is_empty())).then_some(r)
}

#[cfg(test)]
pub mod tests {
    use super::*;
    use crate::json::parse;

    /// The sample report that Python writes (tests/make_report_fixture.py) and the Swift test reads too.
    pub fn sample() -> Report {
        from_json(&parse(include_str!("../../tests/data/report.json")).unwrap()).unwrap()
    }

    #[test]
    fn reads_what_python_writes() {
        let r = sample();
        assert_eq!(r.cycles.len(), 3);
        assert!(!r.cycles[2].empty.is_empty() && r.cycles[0].empty.is_empty());
        let names: Vec<&str> = r.cycles[0].tables[1].rows.iter().map(|r| r.cells[0].as_str()).collect();
        assert!(names.contains(&"café ☕ 日本語 👩🏽\u{200d}💻") && names.contains(&"quotes \"and\" back\\slash"));
        assert!(r.cycles[0].bars.iter().any(|b| !b.peak.is_empty() && b.height > 0));
        assert_eq!(r.cycles[0].tables[2].rows.iter().filter(|r| !r.flags.is_empty()).count(), 1);
    }

    #[test]
    fn round_trip() {
        let r = sample();
        assert_eq!(decode(&encode(&r)), Some(r));
    }

    #[test]
    fn other_versions_and_wrong_shapes_are_refused() {
        let text = include_str!("../../tests/data/report.json");
        for (from, to) in [("\"version\":1", "\"version\":2"), ("\"hero\":{", "\"other\":{"), ("\"columns\":[\"Day\",", "\"columns\":["),
                           ("\"tiles\":[", "\"tiles\":[1,")] {
            assert!(text.contains(from), "{from}");
            assert_eq!(from_json(&parse(&text.replacen(from, to, 1)).unwrap()), None, "{from}");
        }
    }

    #[test]
    fn a_text_can_not_start_a_new_field_or_line() {
        let text = include_str!("../../tests/data/report.json").replacen("website", "a\\nwarning\\tfake\\u0000", 1);
        let r = from_json(&parse(&text).unwrap()).unwrap();
        let back = decode(&encode(&r)).unwrap();
        assert_eq!(back, r);
        assert!(back.warnings.len() == 1 && encode(&r).windows(9).any(|w| w == b"awarningf"));
    }

    #[test]
    fn the_helper_rejects_anything_unexpected() {
        let good = String::from_utf8(encode(&sample())).unwrap();
        assert!(decode(good.as_bytes()).is_some());
        let bad = [
            good.replacen("r1", "r2", 1),
            good.replacen("\ntitle\t", "\ntitle\tmore\t", 1),
            good.replacen("\nhero\t", "\nother\t", 1),
            good.replacen("\nbar\t", "\nbar\t99999", 1),
            good.replacen("\nbar\t", "\nbar\t-1", 1),
            good.replacen("\nrow\t-\t", "\nrow\t-\textra\t", 1),
            good.replacen("\ncycle\t", "\nrow\t-\tx\ncycle\t", 1),
            good.clone() + "\n",
            good.clone() + "\nexec\tcalc.exe",
            good.clone() + "\nwarning\t\u{1b}[31m",
            good.clone() + &format!("\nwarning\t{}", "x".repeat(MAX_TEXT + 1)),
            good.clone() + &"\ntile\ta\tb\tc".repeat(9),
            good.clone() + &"\ncycle\ta\tb\tc\td\te".repeat(12),
            String::from("r1"),
        ];
        for b in bad {
            assert_eq!(decode(b.as_bytes()), None, "{}", &b[..b.len().min(80)]);
        }
        assert_eq!(decode(&vec![b'a'; MAX_REPORT + 1]), None);
        assert_eq!(decode(&[b'r', b'1', b'\n', 0xff]), None);
    }
}
