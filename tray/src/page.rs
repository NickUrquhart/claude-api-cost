//! Where everything in the report window goes: a list of boxes and texts for a given width and
//! scale, which win/window.rs draws. No Windows code here, so it is tested on any computer.

use crate::report::{Cycle, Report, Table};

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Font {
    Small,
    Body,
    Strong,
    Heading,
    Value,
    Title,
    Hero,
}

impl Font {
    pub const ALL: [Font; 7] = [Font::Small, Font::Body, Font::Strong, Font::Heading, Font::Value, Font::Title, Font::Hero];

    /// Height in pixels at 100%, and whether it is semibold.
    pub fn spec(self) -> (i32, bool) {
        match self {
            Font::Small => (12, false),
            Font::Body => (14, false),
            Font::Strong => (14, true),
            Font::Heading => (19, true),
            Font::Value => (23, true),
            Font::Title => (24, true),
            Font::Hero => (44, true),
        }
    }
}

/// What a colour is for; the window picks the colours (light, dark or high contrast).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Ink {
    Card,
    Line,
    Text,
    Muted,
    Accent,
    AccentLit,
    Track,
    Warning,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Align {
    Left,
    Centre,
    Right,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Rect {
    pub x: i32,
    pub y: i32,
    pub w: i32,
    pub h: i32,
}

impl Rect {
    pub fn contains(&self, x: i32, y: i32) -> bool {
        x >= self.x && x < self.x + self.w && y >= self.y && y < self.y + self.h
    }
}

#[derive(Clone, Debug, PartialEq)]
pub enum Op {
    /// A filled box with rounded corners (only the top ones if `flat_base`), and a border if given.
    Box { at: Rect, radius: i32, flat_base: bool, fill: Ink, border: Option<Ink> },
    /// One line of text in its box, cut short with "…" if it doesn't fit.
    Text { at: Rect, font: Font, ink: Ink, align: Align, text: String },
}

impl Op {
    pub fn at(&self) -> Rect {
        match self {
            Op::Box { at, .. } | Op::Text { at, .. } => *at,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Hit {
    /// Show or hide a cycle's daily figures.
    Daily(usize),
    /// A day in a cycle's chart: (cycle, day).
    Day(usize, usize),
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Page {
    pub ops: Vec<Op>,
    pub hits: Vec<(Rect, Hit)>,
    pub height: i32,
}

impl Page {
    pub fn hit(&self, x: i32, y: i32) -> Option<Hit> {
        self.hits.iter().find(|(r, _)| r.contains(x, y)).map(|(_, h)| *h)
    }
}

/// How the page is shown just now.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct View {
    pub width: i32,
    /// Dots per inch: 96 is 100%.
    pub dpi: u32,
    /// Whether each cycle's daily figures are open.
    pub daily: Vec<bool>,
    pub hover: Option<Hit>,
    /// A warning that the figures are old.
    pub stale: Option<String>,
}

/// The narrowest window the tables fit in, and the widest the page gets, at 100%.
pub const MIN_WIDTH: i32 = 640;
const MAX_WIDTH: i32 = 1040;

struct Layout<'a> {
    view: &'a View,
    measure: &'a dyn Fn(Font, &str) -> i32,
    page: Page,
    x: i32,
    w: i32,
    y: i32,
}

pub fn layout(r: &Report, view: &View, measure: &dyn Fn(Font, &str) -> i32) -> Page {
    let mut l = Layout { view, measure, page: Page::default(), x: 0, w: 0, y: 0 };
    let margin = l.px(20);
    l.w = (view.width - 2 * margin).min(l.px(MAX_WIDTH)).max(l.px(200));
    l.x = ((view.width - l.w) / 2).max(margin);
    l.y = margin;
    l.report(r);
    l.page.height = l.y + margin;
    l.page
}

impl Layout<'_> {
    fn px(&self, v: i32) -> i32 {
        (i64::from(v) * i64::from(self.view.dpi.max(48)) + 48).div_euclid(96) as i32
    }

    fn line_height(&self, f: Font) -> i32 {
        self.px(f.spec().0 * 4 / 3 + 1)
    }

    fn text(&mut self, at: Rect, font: Font, ink: Ink, align: Align, text: &str) {
        if !text.is_empty() {
            self.page.ops.push(Op::Text { at, font, ink, align, text: text.into() });
        }
    }

    /// Text over as many lines as it needs; returns the height.
    fn wrapped(&mut self, x: i32, y: i32, w: i32, font: Font, ink: Ink, text: &str) -> i32 {
        let h = self.line_height(font);
        let lines = wrap(text, w, &|t| (self.measure)(font, t));
        for (i, line) in lines.iter().enumerate() {
            self.text(Rect { x, y: y + i as i32 * h, w, h }, font, ink, Align::Left, line);
        }
        lines.len() as i32 * h
    }

    /// A paragraph across the page.
    fn para(&mut self, font: Font, ink: Ink, text: &str) {
        self.y += self.wrapped(self.x, self.y, self.w, font, ink, text);
    }

    /// A card whose content `f` lays out inside (x, y, width), returning its height.
    fn card(&mut self, x: i32, y: i32, w: i32, f: impl FnOnce(&mut Self, i32, i32, i32) -> i32) -> (usize, i32) {
        let pad = self.px(16);
        let i = self.page.ops.len();
        let radius = self.px(8);
        self.page.ops.push(Op::Box { at: Rect { x, y, w, h: 0 }, radius, flat_base: false, fill: Ink::Card, border: Some(Ink::Line) });
        let h = f(self, x + pad, y + pad, w - 2 * pad) + 2 * pad;
        self.set_height(i, h);
        (i, h)
    }

    fn set_height(&mut self, op: usize, height: i32) {
        if let Some(Op::Box { at, .. }) = self.page.ops.get_mut(op) {
            at.h = height;
        }
    }

    fn full_card(&mut self, f: impl FnOnce(&mut Self, i32, i32, i32) -> i32) {
        let (_, h) = self.card(self.x, self.y, self.w, f);
        self.y += h + self.px(12);
    }

    fn report(&mut self, r: &Report) {
        self.para(Font::Title, Ink::Text, &r.title);
        self.para(Font::Body, Ink::Muted, &r.sub);
        if let Some(s) = self.view.stale.clone() {
            self.para(Font::Body, Ink::Warning, &s);
        }
        self.y += self.px(12);
        self.full_card(|l, x, y, w| {
            let mut h = l.wrapped(x, y, w, Font::Body, Ink::Muted, &r.hero[0]);
            let big = l.line_height(Font::Hero);
            l.text(Rect { x, y: y + h, w, h: big }, Font::Hero, Ink::Text, Align::Left, &r.hero[1]);
            h += big;
            h += l.wrapped(x, y + h, w, Font::Body, Ink::Muted, &r.hero[2]);
            for n in &r.hero_notes {
                h += l.wrapped(x, y + h, w, Font::Body, Ink::Warning, n);
            }
            h
        });
        self.tiles(&r.tiles);
        for (i, c) in r.cycles.iter().enumerate() {
            self.cycle(i, c);
        }
        self.y += self.px(12);
        for t in &r.footer {
            self.para(Font::Small, Ink::Muted, t);
        }
        for t in &r.warnings {
            self.para(Font::Small, Ink::Warning, t);
        }
    }

    fn tiles(&mut self, tiles: &[[String; 3]]) {
        let gap = self.px(12);
        let across = ((self.w + gap) / (self.px(200) + gap)).clamp(1, tiles.len().max(1) as i32);
        // Each edge is rounded on its own, so the last tile ends exactly where the cards do.
        let edge = |i: i32| i * (self.w + gap) / across;
        let edges: Vec<i32> = (0..=across).map(edge).collect();
        for row in tiles.chunks(across as usize) {
            let mut cards = Vec::new();
            for (i, t) in row.iter().enumerate() {
                let (x, w) = (self.x + edges[i], edges[i + 1] - edges[i] - gap);
                cards.push(self.card(x, self.y, w, |l, x, y, w| {
                    let mut h = l.wrapped(x, y, w, Font::Body, Ink::Muted, &t[0]);
                    let big = l.line_height(Font::Value);
                    l.text(Rect { x, y: y + h, w, h: big }, Font::Value, Ink::Text, Align::Left, &t[1]);
                    h += big;
                    h + l.wrapped(x, y + h, w, Font::Small, Ink::Muted, &t[2])
                }));
            }
            let tallest = cards.iter().map(|c| c.1).max().unwrap_or(0);
            for (op, _) in cards {
                self.set_height(op, tallest);
            }
            self.y += tallest + gap;
        }
    }

    fn cycle(&mut self, index: usize, c: &Cycle) {
        self.y += self.px(22);
        let h = self.line_height(Font::Heading);
        let title_w = (self.measure)(Font::Heading, &c.title) + self.px(2);
        self.text(Rect { x: self.x, y: self.y, w: title_w, h }, Font::Heading, Ink::Text, Align::Left, &c.title);
        let badge_w = (self.measure)(Font::Small, &c.badge) + self.px(18);
        let badge = Rect { x: self.x + title_w + self.px(8), y: self.y + self.px(3), w: badge_w, h: h - self.px(5) };
        self.page.ops.push(Op::Box { at: badge, radius: badge.h / 2, flat_base: false, fill: Ink::Card, border: Some(Ink::Line) });
        self.text(badge, Font::Small, Ink::Muted, Align::Centre, &c.badge);
        self.y += h;
        self.para(Font::Body, Ink::Muted, &c.sub);
        self.y += self.px(8);
        self.full_card(|l, x, y, w| l.chart_card(index, c, x, y, w));
        for t in c.tables.iter().skip(1) {
            self.full_card(|l, x, y, w| {
                let h = l.wrapped(x, y, w, Font::Strong, Ink::Muted, &t.title) + l.px(6);
                h + l.table(t, x, y + h, w)
            });
        }
        if !c.empty.is_empty() {
            self.full_card(|l, x, y, w| l.wrapped(x, y, w, Font::Body, Ink::Muted, &c.empty));
        }
        for t in &c.warnings {
            self.para(Font::Body, Ink::Warning, t);
        }
    }

    fn chart_card(&mut self, index: usize, c: &Cycle, x: i32, y: i32, w: i32) -> i32 {
        let heading = self.line_height(Font::Strong);
        self.text(Rect { x, y, w: w / 2, h: heading }, Font::Strong, Ink::Muted, Align::Left, &c.chart);
        let lit = match self.view.hover {
            Some(Hit::Day(i, day)) if i == index => Some(day),
            _ => None,
        };
        // The day under the pointer is described beside the heading.
        if let Some(b) = lit.and_then(|d| c.bars.get(d)) {
            self.text(Rect { x: x + w / 2, y, w: w - w / 2, h: heading }, Font::Body, Ink::Text, Align::Right, &b.tip);
        }
        let small = self.line_height(Font::Small);
        let (left, height) = (self.px(54), self.px(170));
        let top = y + heading + self.px(8) + small;
        let one = self.px(1).max(1);
        for (label, at) in &c.axis {
            let ly = top + height - scaled(height, *at);
            self.page.ops.push(Op::Box { at: Rect { x: x + left, y: ly, w: w - left, h: one }, radius: 0, flat_base: false,
                                         fill: Ink::Line, border: None });
            self.text(Rect { x, y: ly - small / 2, w: left - self.px(8), h: small }, Font::Small, Ink::Muted, Align::Right, label);
        }
        let n = c.bars.len().max(1) as i32;
        let slot = |i: i32| x + left + (w - left) * i / n;
        for (i, b) in c.bars.iter().enumerate() {
            let (x0, x1) = (slot(i as i32), slot(i as i32 + 1));
            let bar_w = (x1 - x0 - self.px(4)).min(self.px(24)).max(1);
            let bar_h = if b.height > 0 { scaled(height, b.height).max(one) } else { 0 };
            if bar_h > 0 {
                let at = Rect { x: x0 + (x1 - x0 - bar_w) / 2, y: top + height - bar_h, w: bar_w, h: bar_h };
                let fill = if lit == Some(i) { Ink::AccentLit } else { Ink::Accent };
                self.page.ops.push(Op::Box { at, radius: self.px(4).min(bar_w / 2).min(bar_h), flat_base: true, fill, border: None });
            }
            // Labels can be wider than their day's slot: centred on it, kept inside the card.
            let mut label = |font, ink, text: &str, ly| {
                let tw = (self.measure)(font, text) + self.px(4);
                let lx = ((x0 + x1 - tw) / 2).clamp(x, (x + w - tw).max(x));
                self.text(Rect { x: lx, y: ly, w: tw, h: small }, font, ink, Align::Centre, text);
            };
            label(Font::Small, Ink::Text, &b.peak, top + height - bar_h - small);
            label(Font::Small, if b.today { Ink::Text } else { Ink::Muted }, &b.tick, top + height + small / 4);
            self.page.hits.push((Rect { x: x0, y: top - small, w: x1 - x0, h: height + small }, Hit::Day(index, i)));
        }
        let mut h = top + height + small + small / 2 - y;
        if let Some(daily) = c.tables.first() {
            let open = self.view.daily.get(index).copied().unwrap_or(false);
            let row = self.line_height(Font::Body) + self.px(6);
            let label = format!("{} {}", if open { "▾" } else { "▸" }, daily.title);
            let lw = (self.measure)(Font::Body, &label) + self.px(8);
            let at = Rect { x, y: y + h, w: lw, h: row };
            self.text(at, Font::Body, Ink::Muted, Align::Left, &label);
            self.page.hits.push((at, Hit::Daily(index)));
            h += row;
            if open {
                h += self.table(daily, x, y + h, w.min(self.px(420)));
            }
        }
        h
    }

    fn table(&mut self, t: &Table, x: i32, y: i32, w: i32) -> i32 {
        let gap = self.px(16);
        let meter = t.rows.iter().any(|r| r.share.is_some());
        // The first column takes what the figures leave.
        let widths: Vec<i32> = (1..t.columns.len()).map(|c| {
            let cells = t.rows.iter().map(|r| {
                let flags = if c + 1 == t.columns.len() { r.flags.iter().map(|f| (self.measure)(Font::Small, f)).max() } else { None };
                (self.measure)(Font::Body, &r.cells[c]).max(flags.unwrap_or(0))
            }).max().unwrap_or(0);
            cells.max((self.measure)(Font::Small, &t.columns[c])) + self.px(2)
        }).collect();
        let figures: i32 = widths.iter().map(|v| v + gap).sum();
        let first = (w - figures).max(self.px(80));
        let name_w = if meter {
            let widest = t.rows.iter().map(|r| (self.measure)(Font::Strong, &r.cells[0])).max().unwrap_or(0) + self.px(2);
            widest.min(first * 45 / 100)
        } else {
            first
        };
        let small = self.line_height(Font::Small);
        let body = self.line_height(Font::Body);
        let mut cy = y;
        let columns = |l: &mut Self, cy: i32, h: i32, font, ink, cells: &[String]| {
            let mut right = x + first;
            for (cell, cw) in cells.iter().skip(1).zip(&widths) {
                right += gap + cw;
                l.text(Rect { x: right - cw, y: cy, w: *cw, h }, font, ink, Align::Right, cell);
            }
        };
        self.text(Rect { x, y: cy, w: name_w, h: small }, Font::Small, Ink::Muted, Align::Left, &t.columns[0]);
        columns(self, cy, small, Font::Small, Ink::Muted, &t.columns);
        cy += small + self.px(5);
        let one = self.px(1).max(1);
        for r in &t.rows {
            self.page.ops.push(Op::Box { at: Rect { x, y: cy, w, h: one }, radius: 0, flat_base: false, fill: Ink::Line, border: None });
            cy += self.px(5);
            self.text(Rect { x, y: cy, w: name_w, h: body }, Font::Strong, Ink::Text, Align::Left, &r.cells[0]);
            if let Some(share) = r.share {
                let (mx, mh) = (x + name_w + gap, self.px(8));
                let mw = x + first - mx;
                let my = cy + (body - mh) / 2;
                for (width, fill) in [(mw, Ink::Track), (scaled(mw, share).max(mh), Ink::Accent)] {
                    let at = Rect { x: mx, y: my, w: width.min(mw), h: mh };
                    self.page.ops.push(Op::Box { at, radius: mh / 2, flat_base: false, fill, border: None });
                }
            }
            columns(self, cy, body, Font::Body, Ink::Text, &r.cells);
            cy += body;
            for f in &r.flags {
                let fw = widths.last().copied().unwrap_or(first);
                self.text(Rect { x: x + w - fw, y: cy, w: fw, h: small }, Font::Small, Ink::Warning, Align::Right, f);
                cy += small;
            }
            cy += self.px(5);
        }
        cy - y
    }
}

fn scaled(length: i32, ten_thousandths: u32) -> i32 {
    (i64::from(length) * i64::from(ten_thousandths) / 10_000) as i32
}

/// Split at spaces so that each line fits; a single word that doesn't fit is left to be cut short.
fn wrap(text: &str, w: i32, measure: &dyn Fn(&str) -> i32) -> Vec<String> {
    if measure(text) <= w {
        return vec![text.to_string()];
    }
    let mut lines: Vec<String> = Vec::new();
    let mut line = String::new();
    for word in text.split(' ') {
        let longer = if line.is_empty() { word.to_string() } else { format!("{line} {word}") };
        if line.is_empty() || measure(&longer) <= w {
            line = longer;
        } else {
            lines.push(std::mem::replace(&mut line, word.to_string()));
        }
    }
    lines.push(line);
    lines
}

/// The colours, 0xRRGGBB.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Palette {
    pub back: u32,
    pub card: u32,
    pub line: u32,
    pub text: u32,
    pub muted: u32,
    pub accent: u32,
    pub accent_lit: u32,
    pub track: u32,
    pub warning: u32,
}

pub const LIGHT: Palette = Palette { back: 0xf6f6f6, card: 0xffffff, line: 0xdedede, text: 0x1a1a1a, muted: 0x5c5c5c, accent: 0x2563c9,
                                     accent_lit: 0x5b8fe6, track: 0xdbe6f8, warning: 0x9a4a00 };
pub const DARK: Palette = Palette { back: 0x1c1c1c, card: 0x262626, line: 0x3c3c3c, text: 0xf2f2f2, muted: 0xb0b0b0, accent: 0x5b94ec,
                                    accent_lit: 0x93bafa, track: 0x2f3e58, warning: 0xffad5c };

impl Palette {
    pub fn of(&self, ink: Ink) -> u32 {
        match ink {
            Ink::Card => self.card,
            Ink::Line => self.line,
            Ink::Text => self.text,
            Ink::Muted => self.muted,
            Ink::Accent => self.accent,
            Ink::AccentLit => self.accent_lit,
            Ink::Track => self.track,
            Ink::Warning => self.warning,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::report::tests::sample;

    /// Roughly Segoe UI: enough to see whether things fit.
    fn measure(f: Font, t: &str) -> i32 {
        measure_at(96)(f, t)
    }

    fn measure_at(dpi: i32) -> impl Fn(Font, &str) -> i32 {
        move |f, t| (t.chars().map(|c| if c.is_ascii() { 0.55 } else { 1.0 }).sum::<f64>() * f64::from(f.spec().0 * dpi) / 96.0) as i32
    }

    fn view(width: i32, dpi: u32) -> View {
        View { width, dpi, daily: vec![true, false], ..View::default() }
    }

    #[test]
    fn everything_stays_inside_the_page_at_every_size() {
        let r = sample();
        for dpi in [96u32, 120, 144, 192, 288] {
            for logical in [MIN_WIDTH, 800, 1000, 2400] {
                let width = logical * dpi as i32 / 96;
                let p = layout(&r, &view(width, dpi), &measure_at(dpi as i32));
                for op in &p.ops {
                    let a = op.at();
                    assert!(a.x >= 0 && a.y >= 0 && a.w >= 0 && a.h > 0 && a.x + a.w <= width && a.y + a.h <= p.height,
                            "{dpi} dpi, {logical} wide: {op:?}");
                }
            }
        }
    }

    #[test]
    fn figures_are_never_cut_short() {
        let r = sample();
        let p = layout(&r, &view(MIN_WIDTH, 96), &measure);
        let figures: Vec<&str> = r.cycles.iter().flat_map(|c| &c.tables).flat_map(|t| &t.rows).flat_map(|r| &r.cells[1..]).map(String::as_str).collect();
        let mut seen = 0;
        for op in &p.ops {
            if let Op::Text { at, font, text, align: Align::Right, .. } = op {
                if figures.contains(&text.as_str()) {
                    seen += 1;
                    assert!(measure(*font, text) <= at.w, "{text:?} in {at:?}");
                }
            }
        }
        assert!(seen > 50, "{seen}");
    }

    #[test]
    fn pointing_at_a_day_describes_it_and_clicking_opens_the_daily_figures() {
        let r = sample();
        let mut v = view(900, 96);
        v.daily.clear();
        let p = layout(&r, &v, &measure);
        let (at, hit) = p.hits.iter().find(|(_, h)| matches!(h, Hit::Day(0, 4))).copied().unwrap();
        assert_eq!(p.hit(at.x + 1, at.y + 1), Some(hit));
        assert_eq!(p.hit(0, 0), None);
        let tip = &r.cycles[0].bars[4].tip;
        let shows = |p: &Page| p.ops.iter().any(|o| matches!(o, Op::Text { text, .. } if text == tip));
        assert!(!shows(&p));
        v.hover = Some(hit);
        assert!(shows(&layout(&r, &v, &measure)));
        assert!(p.hits.iter().any(|(_, h)| *h == Hit::Daily(0)));
        v.daily = vec![true];
        assert!(layout(&r, &v, &measure).height > p.height + 300);
    }

    #[test]
    fn long_text_wraps_and_nothing_is_lost() {
        let lines = wrap("one two three four averyveryverylongword five", 60, &|t| t.len() as i32 * 6);
        assert_eq!(lines.join(" "), "one two three four averyveryverylongword five");
        assert!(lines.len() > 3 && lines.iter().filter(|l| l.contains(' ')).all(|l| l.len() <= 10));
    }

    #[test]
    fn text_is_readable_on_every_background() {
        fn luminance(c: u32) -> f64 {
            let ch = |s: u32| {
                let v = f64::from((c >> s) & 0xff) / 255.0;
                if v <= 0.04045 { v / 12.92 } else { ((v + 0.055) / 1.055).powf(2.4) }
            };
            0.2126 * ch(16) + 0.7152 * ch(8) + 0.0722 * ch(0)
        }
        let contrast = |a, b| {
            let (a, b) = (luminance(a), luminance(b));
            (a.max(b) + 0.05) / (a.min(b) + 0.05)
        };
        for p in [LIGHT, DARK] {
            for back in [p.back, p.card] {
                for ink in [p.text, p.muted, p.warning] {
                    assert!(contrast(ink, back) >= 4.5, "{ink:06x} on {back:06x}");
                }
                assert!(contrast(p.accent, back) >= 3.0);
            }
        }
    }

    /// Writes the page as an SVG to target/, for looking at. Run with: cargo test -- --ignored svg
    #[test]
    #[ignore]
    fn svg() {
        for (name, width, palette) in [("light", 960, LIGHT), ("dark", 960, DARK), ("narrow", MIN_WIDTH, LIGHT)] {
            let mut v = view(width, 96);
            v.hover = Some(Hit::Day(0, 4));
            v.stale = Some("Not updated since 09:00. Run: claude-api-cost start".into());
            let p = layout(&sample(), &v, &measure);
            let esc = |t: &str| t.replace('&', "&amp;").replace('<', "&lt;");
            let mut s = format!("<svg xmlns='http://www.w3.org/2000/svg' width='{width}' height='{}' font-family='Helvetica'>\
                                 <rect width='100%' height='100%' fill='#{:06x}'/>", p.height, palette.back);
            for (i, op) in p.ops.iter().enumerate() {
                match op {
                    Op::Box { at, radius, fill, border, .. } => s += &format!(
                        "<rect x='{}' y='{}' width='{}' height='{}' rx='{radius}' fill='#{:06x}' stroke='{}'/>", at.x, at.y, at.w, at.h,
                        palette.of(*fill), border.map_or("none".into(), |b| format!("#{:06x}", palette.of(b)))),
                    Op::Text { at, font, ink, align, text } => {
                        let (x, anchor) = match align {
                            Align::Left => (at.x, "start"),
                            Align::Centre => (at.x + at.w / 2, "middle"),
                            Align::Right => (at.x + at.w, "end"),
                        };
                        s += &format!("<clipPath id='c{i}'><rect x='{}' y='{}' width='{}' height='{}'/></clipPath><text clip-path='url(#c{i})' \
                                       x='{x}' y='{}' font-size='{}' font-weight='{}' text-anchor='{anchor}' fill='#{:06x}'>{}</text>",
                                      at.x, at.y, at.w, at.h, at.y + at.h * 3 / 4, font.spec().0, if font.spec().1 { 600 } else { 400 },
                                      palette.of(*ink), esc(text));
                    }
                }
            }
            std::fs::write(format!("{}/target/report-{name}.svg", env!("CARGO_MANIFEST_DIR")), s + "</svg>").unwrap();
        }
    }
}
