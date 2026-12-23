//! Drawing the tray icon and the menu's coloured dots, in plain Rust (no Windows code), so the
//! shapes are tested on any computer. Windows supplies the number's glyph outlines, already
//! fitted to the pixel grid at the icon's size; they are filled and smoothed here.

use crate::model::Icon;

/// A closed outline, as points in pixels.
pub type Contour = Vec<(f32, f32)>;
/// One character: its outline and how far it moves the pen.
pub type Glyph = (Vec<Contour>, f32);

/// Pixel layout of the icon for a given size.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Layout {
    pub size: i32,
    /// Height of the coloured square holding the number (it starts at the top).
    pub square: i32,
    /// Top row and height of the weekly bar, when there is one.
    pub bar: Option<(i32, i32)>,
}

pub fn layout(size: i32, meter: bool) -> Layout {
    let size = size.clamp(12, 256);
    if !meter {
        return Layout { size, square: size, bar: None };
    }
    let bar_h = ((size as f32 * 0.1875).round() as i32).max(2);
    let gap = (size / 16).max(1);
    Layout { size, square: size - bar_h - gap, bar: Some((size - bar_h, bar_h)) }
}

/// Font height (pixels) for the number.
pub fn font_px(l: &Layout, chars: usize) -> i32 {
    let s = l.size as f32;
    let two = (s * 0.66).min(l.square as f32 * 0.95);
    // A single digit is never smaller than a pair.
    let h = if chars >= 2 { two } else { two.max(l.square as f32 * 0.8) };
    h.round().max(6.0) as i32
}

/// `v` limited to lo..=hi. Unlike `f32::clamp` this never panics: float rounding can leave
/// lo an ulp above hi (a circle whose radius is exactly half its width, at some sizes), and
/// a panic here would abort the whole tray. When lo > hi the result is hi.
fn pin(v: f32, lo: f32, hi: f32) -> f32 {
    v.max(lo).min(hi)
}

fn inside_rounded(x: f32, y: f32, x0: f32, y0: f32, x1: f32, y1: f32, r: f32) -> bool {
    if x < x0 || x > x1 || y < y0 || y > y1 {
        return false;
    }
    // The corner radius can't exceed half the shorter side (NaN or negative counts as square).
    let r = r.max(0.0).min((x1 - x0).min(y1 - y0) / 2.0).max(0.0);
    let cx = pin(x, x0 + r, x1 - r);
    let cy = pin(y, y0 + r, y1 - r);
    (x - cx).powi(2) + (y - cy).powi(2) <= r * r
}

/// Fraction (0-1) of pixel (px, py) inside the rounded rectangle, also limited to x < clip_x.
#[allow(clippy::too_many_arguments)]
fn coverage(px: i32, py: i32, x0: f32, y0: f32, x1: f32, y1: f32, r: f32, clip_x: f32) -> f32 {
    let mut hits = 0;
    for sy in 0..4 {
        for sx in 0..4 {
            let x = px as f32 + (sx as f32 + 0.5) / 4.0;
            let y = py as f32 + (sy as f32 + 0.5) / 4.0;
            if x < clip_x && inside_rounded(x, y, x0, y0, x1, y1, r) {
                hits += 1;
            }
        }
    }
    hits as f32 / 16.0
}

fn rgb(c: u32) -> (f32, f32, f32) {
    (((c >> 16) & 0xff) as f32, ((c >> 8) & 0xff) as f32, (c & 0xff) as f32)
}

fn lerp(a: (f32, f32, f32), b: (f32, f32, f32), t: f32) -> (f32, f32, f32) {
    (a.0 + (b.0 - a.0) * t, a.1 + (b.1 - a.1) * t, a.2 + (b.2 - a.2) * t)
}

fn bgra(c: (f32, f32, f32), alpha: f32, premultiply: bool) -> u32 {
    let a = alpha.clamp(0.0, 1.0);
    let k = if premultiply { a } else { 1.0 };
    let ch = |v: f32| ((v * k).round().clamp(0.0, 255.0)) as u32;
    ((a * 255.0).round() as u32) << 24 | ch(c.0) << 16 | ch(c.1) << 8 | ch(c.2)
}

const TRACK: u32 = 0x8a8a8a;
const TRACK_ALPHA: f32 = 0.55;

/// The icon as top-down 0xAARRGGBB pixels with straight (not premultiplied) alpha, which is what
/// Windows expects for icons. `text` is the number's coverage (0-255) per pixel, same size.
pub fn icon_pixels(spec: &Icon, l: &Layout, text: &[u8]) -> Vec<u32> {
    let s = l.size;
    if s <= 0 {
        return Vec::new();
    }
    let fill = rgb(spec.fill);
    let ink = rgb(spec.ink);
    let sq = l.square as f32;
    let r = s as f32 * 0.18;
    let mut out = vec![0u32; (s * s) as usize];
    for y in 0..s {
        for x in 0..s {
            let i = (y * s + x) as usize;
            if y < l.square {
                let a = coverage(x, y, 0.0, 0.0, s as f32, sq, r, f32::MAX);
                if a > 0.0 {
                    let t = f32::from(*text.get(i).unwrap_or(&0)) / 255.0;
                    out[i] = bgra(lerp(fill, ink, t), a, false);
                }
            } else if let (Some((top, h)), Some((frac, colour))) = (l.bar, spec.meter) {
                let (y0, y1) = (top as f32, (top + h) as f32);
                let br = h as f32 / 2.0;
                let full = coverage(x, y, 0.0, y0, s as f32, y1, br, f32::MAX);
                let used = coverage(x, y, 0.0, y0, s as f32, y1, br, (frac as f32 * s as f32).max(if frac > 0.0 { 1.0 } else { 0.0 }));
                if full > 0.0 {
                    // Used part in the limit's colour over the grey track.
                    let a = used + (full - used) * TRACK_ALPHA;
                    let c = if a > 0.0 { lerp(rgb(TRACK), rgb(colour), used / a) } else { rgb(TRACK) };
                    out[i] = bgra(c, a, false);
                }
            }
        }
    }
    out
}

/// Fill a box (x, y, width, height) with smooth rounded corners on an opaque 0xRRGGBB picture, clipped to
/// it. `flat_base` keeps the bottom corners square.
pub fn fill_box(out: &mut [u32], (w, h): (i32, i32), (x, y, bw, bh): (i32, i32, i32, i32), radius: i32, flat_base: bool, colour: u32) {
    let r = radius.clamp(0, (bw / 2).min(if flat_base { bh } else { bh / 2 }).max(0));
    // A flat base is a taller rounded box whose lower corners fall outside.
    let round_h = if flat_base { bh + r } else { bh };
    let ink = rgb(colour);
    for py in y.max(0)..(y + bh).min(h) {
        let corner_row = py < y + r || py >= y + round_h - r;
        for px in x.max(0)..(x + bw).min(w) {
            let Some(p) = out.get_mut((py * w + px) as usize) else { continue };
            if corner_row && (px < x + r || px >= x + bw - r) {
                let a = coverage(px - x, py - y, 0.0, 0.0, bw as f32, round_h as f32, r as f32, f32::MAX);
                *p = bgra(lerp(rgb(*p), ink, a), 1.0, false) & 0xff_ffff;
            } else {
                *p = colour;
            }
        }
    }
}

/// A filled circle for a menu line, premultiplied (what Windows menus expect).
pub fn dot_pixels(colour: u32, size: i32) -> Vec<u32> {
    let s = size.clamp(8, 128);
    let d = s as f32 * 0.6;
    let o = (s as f32 - d) / 2.0;
    let mut out = vec![0u32; (s * s) as usize];
    for y in 0..s {
        for x in 0..s {
            let a = coverage(x, y, o, o, o + d, o + d, d / 2.0, f32::MAX);
            if a > 0.0 {
                out[(y * s + x) as usize] = bgra(rgb(colour), a, true);
            }
        }
    }
    out
}

/// One glyph's outline as GDI returns it (GetGlyphOutline with GGO_NATIVE): closed contours of
/// points in pixels, y up from the baseline. Curves are split into short straight lines.
pub fn parse_outline(buf: &[u8]) -> Vec<Contour> {
    // Never panics, whatever the bytes: every read below is bounds-checked first.
    fn fixed(b: &[u8]) -> f32 {
        let fract = u16::from_le_bytes([b[0], b[1]]) as f32 / 65536.0;
        i16::from_le_bytes([b[2], b[3]]) as f32 + fract
    }
    fn point(b: &[u8]) -> (f32, f32) {
        (fixed(&b[0..4]), fixed(&b[4..8]))
    }
    const STEPS: usize = 8;
    let mut contours = Vec::new();
    let mut at = 0;
    while at + 16 <= buf.len() {
        let cb = u32::from_le_bytes(buf[at..at + 4].try_into().unwrap()) as usize;
        if cb < 16 || cb > buf.len() - at {
            break;
        }
        let end = at + cb;
        let start = point(&buf[at + 8..at + 16]);
        let mut pts = vec![start];
        let mut i = at + 16;
        while i + 4 <= end {
            let kind = u16::from_le_bytes([buf[i], buf[i + 1]]);
            let n = u16::from_le_bytes([buf[i + 2], buf[i + 3]]) as usize;
            if i + 4 + n * 8 > end {
                break;
            }
            let p: Vec<(f32, f32)> = (0..n).map(|k| point(&buf[i + 4 + k * 8..i + 12 + k * 8])).collect();
            let mut cur = *pts.last().unwrap();
            match kind {
                2 => {
                    // Quadratic B-spline: on-curve points are implied halfway between control points.
                    for k in 0..n.saturating_sub(1) {
                        let b = p[k];
                        let c = if k + 2 == n { p[k + 1] } else { ((p[k].0 + p[k + 1].0) / 2.0, (p[k].1 + p[k + 1].1) / 2.0) };
                        for s in 1..=STEPS {
                            let t = s as f32 / STEPS as f32;
                            let u = 1.0 - t;
                            pts.push((u * u * cur.0 + 2.0 * u * t * b.0 + t * t * c.0, u * u * cur.1 + 2.0 * u * t * b.1 + t * t * c.1));
                        }
                        cur = c;
                    }
                }
                3 => {
                    for k in (0..n.saturating_sub(2)).step_by(3) {
                        let (b, c, d) = (p[k], p[k + 1], p[k + 2]);
                        for s in 1..=STEPS {
                            let t = s as f32 / STEPS as f32;
                            let u = 1.0 - t;
                            let (w0, w1, w2, w3) = (u * u * u, 3.0 * u * u * t, 3.0 * u * t * t, t * t * t);
                            pts.push((w0 * cur.0 + w1 * b.0 + w2 * c.0 + w3 * d.0, w0 * cur.1 + w1 * b.1 + w2 * c.1 + w3 * d.1));
                        }
                        cur = d;
                    }
                }
                _ => pts.extend_from_slice(&p),
            }
            i += 4 + n * 8;
        }
        contours.push(pts);
        at = end;
    }
    contours
}

/// The number's coverage (0-255 per pixel of the icon). `glyphs` are each character's outline
/// (contours in pixels, y up from the baseline) and advance. They are set side by side and centred
/// on their ink in the coloured square, moved by whole pixels only so that edges Windows fitted to
/// the pixel grid stay sharp. None when there is nothing to draw.
pub fn text_coverage(glyphs: &[Glyph], l: &Layout) -> Option<Vec<u8>> {
    let mut placed = Vec::new();
    let (mut x0, mut x1, mut bot, mut top) = (f32::MAX, f32::MIN, f32::MAX, f32::MIN);
    let mut pen = 0.0;
    for (contours, advance) in glyphs {
        for c in contours {
            let c: Contour = c.iter().map(|&(x, y)| (x + pen, y)).collect();
            for &(x, y) in &c {
                x0 = x0.min(x);
                x1 = x1.max(x);
                bot = bot.min(y);
                top = top.max(y);
            }
            placed.push(c);
        }
        pen += advance;
    }
    if !(x1 > x0 && top > bot) {
        return None;
    }
    let dx = ((l.size as f32 - (x1 - x0)) / 2.0).floor() - x0;
    let baseline = ((l.square as f32 - (top - bot)) / 2.0).floor() + top;
    for c in &mut placed {
        for p in c.iter_mut() {
            *p = (p.0 + dx, baseline - p.1);
        }
    }
    // Only the square holds text.
    let mut cov = fill(&placed, l.size, l.square);
    cov.resize((l.size * l.size) as usize, 0.0);
    Some(cov.into_iter().map(|c| (c * 255.0).round() as u8).collect())
}

/// Coverage (0-1) of each pixel of a w x h image by closed contours (pixel units, y down),
/// non-zero winding. 16 rows of samples per pixel, exact across each row.
pub fn fill(contours: &[Contour], w: i32, h: i32) -> Vec<f32> {
    const SUB: usize = 16;
    if w <= 0 || h <= 0 {
        return Vec::new();
    }
    let mut out = vec![0f32; (w * h) as usize];
    let mut edges = Vec::new();
    for c in contours {
        for k in 0..c.len() {
            let (a, b) = (c[k], c[(k + 1) % c.len()]);
            // Level edges cover nothing; edges with a non-finite end would poison the sums.
            if a.1 != b.1 && [a.0, a.1, b.0, b.1].iter().all(|v| v.is_finite()) {
                edges.push((a, b));
            }
        }
    }
    let mut xs: Vec<(f32, i32)> = Vec::new();
    for py in 0..h {
        let row = &mut out[(py * w) as usize..((py + 1) * w) as usize];
        for sub in 0..SUB {
            let y = py as f32 + (sub as f32 + 0.5) / SUB as f32;
            xs.clear();
            for &((x0, y0), (x1, y1)) in &edges {
                let (lo, hi) = if y0 < y1 { (y0, y1) } else { (y1, y0) };
                if y >= lo && y < hi {
                    xs.push((x0 + (y - y0) / (y1 - y0) * (x1 - x0), if y1 > y0 { 1 } else { -1 }));
                }
            }
            xs.sort_by(|a, b| a.0.total_cmp(&b.0));
            // Walk the spans where the winding is non-zero.
            let mut wind = 0;
            let mut start = 0f32;
            for &(x, d) in xs.iter() {
                let was = wind;
                wind += d;
                if was == 0 && wind != 0 {
                    start = x;
                } else if was != 0 && wind == 0 {
                    add_span(row, start, x, 1.0 / SUB as f32);
                }
            }
        }
    }
    for v in &mut out {
        *v = v.clamp(0.0, 1.0);
    }
    out
}

fn add_span(row: &mut [f32], a: f32, b: f32, weight: f32) {
    let w = row.len() as f32;
    let (a, b) = (pin(a, 0.0, w), pin(b, 0.0, w));
    if b <= a { // pin never returns NaN, so NaN input ends up here too
        return;
    }
    let (ia, ib) = (a.floor() as usize, b.floor() as usize);
    if ia == ib {
        row[ia] += (b - a) * weight;
        return;
    }
    row[ia] += (ia as f32 + 1.0 - a) * weight;
    let n = row.len();
    for v in &mut row[ia + 1..ib.min(n)] {
        *v += weight;
    }
    if ib < row.len() {
        row[ib] += (b - ib as f32) * weight;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::Band;

    fn alpha(p: u32) -> u32 {
        p >> 24
    }

    #[test]
    fn layout_fits_every_size() {
        for size in [12, 16, 20, 24, 32, 48, 64] {
            for meter in [false, true] {
                let l = layout(size, meter);
                assert!(l.square > 0 && l.square <= size);
                if let Some((top, h)) = l.bar {
                    assert!(top > l.square && top + h == size && h >= 2, "{l:?}");
                }
                assert!(font_px(&l, 2) <= l.square);
                assert!(font_px(&l, 1) >= font_px(&l, 2) && font_px(&l, 1) <= l.square);
            }
        }
        assert_eq!(layout(16, true), Layout { size: 16, square: 12, bar: Some((13, 3)) });
    }

    #[test]
    fn icon_has_square_text_and_weekly_bar() {
        let l = layout(16, true);
        let spec = Icon { text: "17".into(), fill: Band::Good.fill(), ink: 0x000000, meter: Some((0.5, Band::Critical.fill())) };
        let mut text = vec![0u8; 256];
        text[6 * 16 + 8] = 255; // one fully covered text pixel
        let px = icon_pixels(&spec, &l, &text);
        assert_eq!(px[6 * 16 + 8], 0xff000000); // ink, opaque
        assert_eq!(px[6 * 16 + 2] & 0xffffff, Band::Good.fill()); // fill
        assert!(alpha(px[0]) < 255); // rounded corner
        assert_eq!(px[12 * 16 + 8], 0); // the gap row is empty
        assert_eq!(px[14 * 16 + 3] & 0xffffff, Band::Critical.fill()); // used part of the bar
        let track = px[14 * 16 + 12];
        assert_eq!(track & 0xffffff, TRACK);
        assert!(alpha(track) > 100 && alpha(track) < 160);
    }

    #[test]
    fn dot_is_round_and_premultiplied() {
        let px = dot_pixels(0xdc3c3d, 16);
        assert_eq!(px[8 * 16 + 8], 0xffdc3c3d);
        assert_eq!(px[0], 0);
        let edge = px.iter().copied().find(|p| alpha(*p) > 0 && alpha(*p) < 255).unwrap();
        assert!(((edge >> 16) & 0xff) <= alpha(edge));
    }
    #[test]
    fn fill_covers_exactly_the_shape() {
        // A 2 x 2 square from (1, 1), and one shifted half a pixel right.
        let sq = |x: f32, y: f32| vec![(x, y), (x + 2.0, y), (x + 2.0, y + 2.0), (x, y + 2.0)];
        let c = fill(&[sq(1.0, 1.0)], 4, 4);
        assert_eq!(c[4 + 1], 1.0);
        assert_eq!(c[2 * 4 + 2], 1.0);
        assert_eq!(c[0], 0.0);
        assert_eq!(c[3 * 4 + 3], 0.0);
        let c = fill(&[sq(1.5, 1.0)], 4, 4);
        assert!((c[4 + 1] - 0.5).abs() < 1e-6 && c[4 + 2] == 1.0 && (c[4 + 3] - 0.5).abs() < 1e-6);
        // A hole drawn the other way round stays empty (non-zero winding).
        let mut hole = sq(1.0, 1.0);
        hole.reverse();
        let c = fill(&[vec![(0.0, 0.0), (4.0, 0.0), (4.0, 4.0), (0.0, 4.0)], hole], 4, 4);
        assert_eq!(c[0], 1.0);
        assert_eq!(c[4 + 1], 0.0);
    }

    #[test]
    fn outline_parses_lines_and_curves() {
        let fx = |v: f32| {
            let whole = v.floor();
            let mut b = (((v - whole) * 65536.0) as u16).to_le_bytes().to_vec();
            b.extend_from_slice(&(whole as i16).to_le_bytes());
            b
        };
        let pt = |x: f32, y: f32| [fx(x), fx(y)].concat();
        let mut curves = Vec::new();
        curves.extend_from_slice(&1u16.to_le_bytes()); // a line to (4, 0)
        curves.extend_from_slice(&1u16.to_le_bytes());
        curves.extend(pt(4.0, 0.0));
        curves.extend_from_slice(&2u16.to_le_bytes()); // a curve through (4, 4) to (0, 4)
        curves.extend_from_slice(&2u16.to_le_bytes());
        curves.extend(pt(4.0, 4.0));
        curves.extend(pt(0.0, 4.0));
        let mut buf = Vec::new();
        buf.extend_from_slice(&(16 + curves.len() as u32).to_le_bytes());
        buf.extend_from_slice(&24u32.to_le_bytes());
        buf.extend(pt(0.0, -0.5));
        buf.extend(curves);
        let c = parse_outline(&buf);
        assert_eq!(c.len(), 1);
        assert_eq!(c[0][0], (0.0, -0.5));
        assert_eq!(c[0][1], (4.0, 0.0));
        assert_eq!(*c[0].last().unwrap(), (0.0, 4.0));
        assert_eq!(c[0].len(), 2 + 8);
        // Cut short: nothing read past the end.
        assert!(parse_outline(&buf[..buf.len() - 3]).is_empty(), "a contour cut short is dropped whole");
        assert!(parse_outline(&[0u8; 7]).is_empty());
    }
    #[test]
    fn text_is_centred_on_its_ink_in_whole_pixels() {
        // Two 4 x 6 "digits" with an advance of 5, on whole pixels like hinted glyphs.
        let digit = |x: f32, y: f32| vec![vec![(x, y), (x + 4.0, y), (x + 4.0, y + 6.0), (x, y + 6.0)]];
        let l = layout(16, true);
        let cov = text_coverage(&[(digit(1.0, 0.0), 5.0), (digit(1.0, 0.0), 5.0)], &l).unwrap();
        let ink: Vec<(i32, i32)> = (0..16 * 16).filter(|&i| cov[i as usize] > 0).map(|i| (i % 16, i / 16)).collect();
        let (left, right) = (ink.iter().map(|p| p.0).min().unwrap(), ink.iter().map(|p| p.0).max().unwrap());
        let (top, bottom) = (ink.iter().map(|p| p.1).min().unwrap(), ink.iter().map(|p| p.1).max().unwrap());
        assert_eq!((left, right), (3, 11)); // 9 wide in 16: 3 either side, rounded down
        assert_eq!((top, bottom), (3, 8)); // 6 high in the 12-pixel square
        assert!(ink.iter().all(|&(x, y)| cov[(y * 16 + x) as usize] == 255), "whole pixels only");
        assert!(cov[(12 * 16) as usize..].iter().all(|&c| c == 0), "nothing below the square");
        assert_eq!(text_coverage(&[(vec![], 5.0)], &l), None);
    }

    // ---------------------------------------------------------------- robustness sweeps

    /// A small deterministic generator (xorshift64*), so failures reproduce.
    struct Rng(u64);
    impl Rng {
        fn next(&mut self) -> u64 {
            self.0 ^= self.0 >> 12;
            self.0 ^= self.0 << 25;
            self.0 ^= self.0 >> 27;
            self.0.wrapping_mul(0x2545_f491_4f6c_dd1d)
        }
        fn below(&mut self, n: usize) -> usize {
            (self.next() >> 11) as usize % n.max(1)
        }
    }

    fn fx(v: f32) -> Vec<u8> {
        let whole = v.floor();
        let mut b = (((v - whole) * 65536.0) as u16).to_le_bytes().to_vec();
        b.extend_from_slice(&(whole as i16).to_le_bytes());
        b
    }
    fn pt(x: f32, y: f32) -> Vec<u8> {
        [fx(x), fx(y)].concat()
    }
    /// One TTPOLYGONHEADER with its curves: (kind, points).
    fn contour(start: (f32, f32), curves: &[(u16, &[(f32, f32)])]) -> Vec<u8> {
        let mut body = Vec::new();
        for (kind, pts) in curves {
            body.extend_from_slice(&kind.to_le_bytes());
            body.extend_from_slice(&(pts.len() as u16).to_le_bytes());
            for p in *pts {
                body.extend(pt(p.0, p.1));
            }
        }
        let mut out = (16 + body.len() as u32).to_le_bytes().to_vec();
        out.extend_from_slice(&24u32.to_le_bytes());
        out.extend(pt(start.0, start.1));
        out.extend(body);
        out
    }

    #[test]
    fn dot_never_panics_at_any_size() {
        // Reproduced abort: f32::clamp panicked (min > max by an ulp) at 13, 21, 26, 31, 42, ...
        for size in 0..=200 {
            let px = dot_pixels(0xdc3c3d, size);
            let s = size.clamp(8, 128) as usize;
            assert_eq!(px.len(), s * s, "size {size}");
            let centre = px[(s / 2) * s + s / 2];
            assert_eq!(centre, 0xffdc3c3d, "size {size}: opaque centre");
            assert_eq!(px[0], 0, "size {size}: round, so the corner is empty");
            for p in &px {
                // Premultiplied: no channel exceeds alpha.
                assert!(((p >> 16) & 0xff) <= p >> 24 && ((p >> 8) & 0xff) <= p >> 24 && (p & 0xff) <= p >> 24);
            }
            // Symmetric left to right and top to bottom (a circle centred in its square).
            for y in 0..s {
                for x in 0..s {
                    assert_eq!(alpha(px[y * s + x]), alpha(px[y * s + (s - 1 - x)]), "size {size}");
                    assert_eq!(alpha(px[y * s + x]), alpha(px[(s - 1 - y) * s + x]), "size {size}");
                }
            }
        }
    }

    #[test]
    fn inside_rounded_survives_inverted_and_odd_bounds() {
        // lo > hi by an ulp, by a lot, a radius too big, negative, NaN, infinite.
        let e = f32::EPSILON;
        for (x1, r) in [(13.0f32 * 0.6, 13.0 * 0.6 / 2.0), (1.0, 0.5 + e), (1.0, 5.0), (1.0, -1.0), (1.0, f32::NAN),
                        (1.0, f32::INFINITY), (0.0, 1.0), (-1.0, 1.0)] {
            for k in 0..=20 {
                let v = k as f32 / 20.0 * x1.abs().max(1.0);
                let _ = inside_rounded(v, v, 0.0, 0.0, x1, x1, r);
            }
        }
        assert!(inside_rounded(0.5, 0.5, 0.0, 0.0, 1.0, 1.0, 0.5)); // the centre
        assert!(!inside_rounded(0.01, 0.01, 0.0, 0.0, 1.0, 1.0, 0.5)); // the corner of a circle
        assert!(inside_rounded(0.01, 0.01, 0.0, 0.0, 1.0, 1.0, f32::NAN)); // square
    }

    #[test]
    fn icon_pixels_never_panic_at_any_size_or_fraction() {
        let fracs = [0.0, 1e-9, 0.37, 1.0, 1.5, f64::NAN, f64::INFINITY, -2.0];
        let mut text = vec![0u8; 256 * 256];
        text[300] = 255;
        for size in 12..=256 {
            for meter in [false, true] {
                let l = layout(size, meter);
                assert_eq!(l.size, size);
                assert!(l.square > 0 && l.square <= size);
                assert!(font_px(&l, 1) > 0 && font_px(&l, 2) > 0);
                // A few fractions per size keeps this quick; every fraction runs at several sizes.
                let which: Vec<f64> = if meter {
                    if size % 17 == 12 { fracs.to_vec() } else { vec![fracs[size as usize % fracs.len()]] }
                } else {
                    vec![0.0]
                };
                for frac in which {
                    let spec = Icon { text: "17".into(), fill: 0x2ecc71, ink: 0, meter: meter.then_some((frac, 0xdc3c3d)) };
                    let px = icon_pixels(&spec, &l, &text[..(size * size) as usize]);
                    assert_eq!(px.len(), (size * size) as usize);
                    if meter && frac >= 1.0 && frac.is_finite() {
                        // Full: the bar's middle is all the limit's colour.
                        let (top, h) = l.bar.unwrap();
                        assert_eq!(px[((top + h / 2) * size + size / 2) as usize] & 0xffffff, 0xdc3c3d, "{size}");
                    }
                }
            }
        }
        // Fewer or shorter text bytes than pixels, and a layout that is not real.
        let spec = Icon { text: "1".into(), fill: 0, ink: 0, meter: None };
        assert_eq!(icon_pixels(&spec, &layout(16, false), &[]).len(), 256);
        assert!(icon_pixels(&spec, &Layout { size: 0, square: 0, bar: None }, &[]).is_empty());
        assert!(icon_pixels(&spec, &Layout { size: -4, square: 2, bar: None }, &[]).is_empty());
    }

    #[test]
    fn meter_fraction_sets_the_used_width() {
        let l = layout(32, true);
        let (top, h) = l.bar.unwrap();
        let row = (top + h / 2) * 32;
        let used = |frac: f64| {
            let spec = Icon { text: "1".into(), fill: 0, ink: 0, meter: Some((frac, 0xdc3c3d)) };
            let px = icon_pixels(&spec, &l, &[]);
            (4..28).filter(|&x| px[(row + x) as usize] & 0xffffff == 0xdc3c3d).count()
        };
        assert_eq!(used(0.0), 0);
        assert_eq!(used(f64::NAN), 0);
        assert_eq!(used(-1.0), 0);
        assert!(used(1e-9) <= 1);
        assert_eq!(used(0.5), 12); // columns 4..16
        assert_eq!(used(1.0), 24);
        assert_eq!(used(7.0), 24);
    }

    // ---------------------------------------------------------------- outline parser

    #[test]
    fn outline_line_cubic_and_contour_shapes() {
        // Cubic (kind 3): one curve of three points, from (0, 0): 8 steps, ending on the last point.
        let cubic = contour((0.0, 0.0), &[(3, &[(0.0, 4.0), (4.0, 4.0), (4.0, 0.0)])]);
        let c = parse_outline(&cubic);
        assert_eq!(c.len(), 1);
        assert_eq!(c[0].len(), 1 + 8);
        assert_eq!(c[0][0], (0.0, 0.0));
        assert_eq!(*c[0].last().unwrap(), (4.0, 0.0));
        // Symmetric curve: its midpoint (t = 0.5) is (2, 3).
        assert!((c[0][4].0 - 2.0).abs() < 1e-4 && (c[0][4].1 - 3.0).abs() < 1e-4, "{:?}", c[0][4]);
        // Two cubics in one curve record: six points.
        let two = contour((0.0, 0.0), &[(3, &[(1.0, 1.0), (2.0, 1.0), (3.0, 0.0), (4.0, -1.0), (5.0, -1.0), (6.0, 0.0)])]);
        assert_eq!(parse_outline(&two)[0].len(), 1 + 16);
        // A cubic record with leftover points ignores the remainder (4 points: one curve).
        let ragged = contour((0.0, 0.0), &[(3, &[(1.0, 1.0), (2.0, 1.0), (3.0, 0.0), (9.0, 9.0)])]);
        assert_eq!(parse_outline(&ragged)[0].len(), 1 + 8);
        // Several contours back to back, then a trailing partial header (ignored).
        let mut buf = contour((0.0, 0.0), &[(1, &[(1.0, 0.0), (1.0, 1.0)])]);
        buf.extend(contour((5.0, 5.0), &[(1, &[(6.0, 5.0)])]));
        buf.extend(contour((7.0, 7.0), &[]));
        buf.extend_from_slice(&[16, 0, 0, 0, 24, 0, 0, 0, 1, 2]); // 10 bytes: not a whole header
        let c = parse_outline(&buf);
        assert_eq!(c, vec![vec![(0.0, 0.0), (1.0, 0.0), (1.0, 1.0)], vec![(5.0, 5.0), (6.0, 5.0)], vec![(7.0, 7.0)]]);
        // An unknown curve kind is read as straight lines; zero points adds nothing.
        let odd = contour((0.0, 0.0), &[(9, &[(2.0, 2.0)]), (1, &[]), (2, &[]), (3, &[]), (1, &[(3.0, 3.0)])]);
        assert_eq!(parse_outline(&odd), vec![vec![(0.0, 0.0), (2.0, 2.0), (3.0, 3.0)]]);
        // A quadratic with one point (no control and end pair) adds nothing and does not panic.
        assert_eq!(parse_outline(&contour((0.0, 0.0), &[(2, &[(1.0, 1.0)])])), vec![vec![(0.0, 0.0)]]);
    }

    #[test]
    fn outline_rejects_bad_sizes() {
        // cb < 16: stops there (and does not loop).
        for cb in [0u32, 1, 15] {
            let mut b = cb.to_le_bytes().to_vec();
            b.extend_from_slice(&[0; 28]);
            assert!(parse_outline(&b).is_empty(), "cb {cb}");
        }
        // Huge cb, including ones that would overflow an addition.
        for cb in [u32::MAX, u32::MAX - 15, 1 << 31, 33, 1000] {
            let mut b = cb.to_le_bytes().to_vec();
            b.extend_from_slice(&[0; 28]);
            assert!(parse_outline(&b).is_empty(), "cb {cb}");
        }
        // A curve record claiming more points than the contour holds: the contour keeps its start.
        let mut b = contour((1.0, 2.0), &[(1, &[(3.0, 3.0)])]);
        let at = 16 + 2;
        b[at] = 50; // n = 50 points, but only one is there
        assert_eq!(parse_outline(&b), vec![vec![(1.0, 2.0)]]);
        // Exactly 16 bytes: a start point and nothing else.
        assert_eq!(parse_outline(&contour((1.0, 2.0), &[])), vec![vec![(1.0, 2.0)]]);
        assert!(parse_outline(&[]).is_empty());
    }

    #[test]
    fn outline_parser_never_panics_on_random_or_truncated_input() {
        let mut rng = Rng(0x1234_5678_9abc_def1);
        let ok_points = |c: &[Contour]| c.iter().flatten().all(|p| p.0.is_finite() && p.1.is_finite());
        // Pure noise, with sizes and kinds biased toward the interesting small values.
        for _ in 0..20_000 {
            let n = rng.below(160);
            let mut buf: Vec<u8> = (0..n).map(|_| rng.next() as u8).collect();
            if n >= 16 && rng.below(2) == 0 {
                buf[0] = (16 + rng.below(100)) as u8;
                buf[1..4].fill(0);
            }
            assert!(ok_points(&parse_outline(&buf)));
        }
        // Valid outlines, cut at every length and with random bytes flipped.
        let valid = {
            let mut b = contour((0.0, 0.0), &[(1, &[(4.0, 0.0)]), (2, &[(4.0, 4.0), (0.0, 4.0)]), (3, &[(0.0, 2.0), (1.0, 1.0), (0.0, 0.0)])]);
            b.extend(contour((1.0, 1.0), &[(2, &[(2.0, 1.0), (2.0, 2.0), (1.0, 2.0)])]));
            b
        };
        assert_eq!(parse_outline(&valid).len(), 2);
        for len in 0..=valid.len() {
            let c = parse_outline(&valid[..len]);
            // Exactly the contours that are whole: the first ends at its own cb.
            let first = u32::from_le_bytes(valid[0..4].try_into().unwrap()) as usize;
            let expect = usize::from(len >= first) + usize::from(len == valid.len());
            assert_eq!(c.len(), expect, "cut at {len}");
        }
        for _ in 0..20_000 {
            let mut b = valid.clone();
            for _ in 0..1 + rng.below(4) {
                let i = rng.below(b.len());
                b[i] = rng.next() as u8;
            }
            b.truncate(rng.below(b.len() + 1));
            assert!(ok_points(&parse_outline(&b)));
        }
    }

    // ---------------------------------------------------------------- fill and text

    fn area(cov: &[f32]) -> f32 {
        cov.iter().sum()
    }

    #[test]
    fn fill_area_of_diagonal_and_curved_shapes() {
        // Right triangle, legs 4: area 8, exact because each sample row is integrated exactly.
        let tri = vec![(0.0, 0.0), (4.0, 0.0), (0.0, 4.0)];
        let c = fill(std::slice::from_ref(&tri), 4, 4);
        assert!((area(&c) - 8.0).abs() < 1e-3, "{}", area(&c));
        // The diagonal pixel is half covered; the one above it fully, the one below not at all.
        assert!((c[2 * 4 + 1] - 0.5).abs() < 0.02 && c[4 + 1] == 1.0 && c[3 * 4 + 3] == 0.0);
        // The same triangle wound the other way round fills the same.
        let mut rev = tri;
        rev.reverse();
        assert!((area(&fill(&[rev], 4, 4)) - 8.0).abs() < 1e-3);
        // A circle of radius 6 as a 720-gon: area close to pi r^2.
        let circle: Contour = (0..720).map(|k| {
            let a = k as f32 / 720.0 * std::f32::consts::TAU;
            (8.0 + 6.0 * a.cos(), 8.0 + 6.0 * a.sin())
        }).collect();
        let a = area(&fill(&[circle], 16, 16));
        assert!((a - std::f32::consts::PI * 36.0).abs() < 0.2, "{a}");
        // A parsed quadratic outline (a half disc-like bump) has the analytic area of its curve:
        // from (0, 4) with control (4, -4) to (8, 4), closed by the straight line back: the
        // parabola's area is 2/3 of the base times the height: 2/3 * 8 * 4 = 21.33 (control at 4
        // above the chord means the curve peaks halfway, at 4).
        let q = parse_outline(&contour((0.0, 4.0), &[(2, &[(4.0, -4.0), (8.0, 4.0)])]));
        let a = area(&fill(&q, 8, 8));
        assert!((a - 64.0 / 3.0).abs() < 0.5, "{a}"); // 8 straight pieces fall a little short
    }

    #[test]
    fn fill_overlap_and_out_of_bounds() {
        let rect = |x0: f32, y0: f32, x1: f32, y1: f32| vec![(x0, y0), (x1, y0), (x1, y1), (x0, y1)];
        // Two overlapping contours wound the same way (winding 2): the union, never double.
        let c = fill(&[rect(0.0, 0.0, 3.0, 3.0), rect(2.0, 0.0, 5.0, 3.0)], 6, 3);
        assert!((area(&c) - 15.0).abs() < 1e-3, "{}", area(&c));
        assert!(c.iter().all(|&v| v <= 1.0));
        // The very same square twice is just that square.
        assert!((area(&fill(&[rect(1.0, 1.0, 3.0, 3.0), rect(1.0, 1.0, 3.0, 3.0)], 4, 4)) - 4.0).abs() < 1e-3);
        // Winding +1, -1 and +1 again over one square nets +1: still filled.
        let mut rev = rect(1.0, 1.0, 3.0, 3.0);
        rev.reverse();
        let c = fill(&[rect(0.0, 0.0, 4.0, 4.0), rev.clone(), rect(1.0, 1.0, 3.0, 3.0)], 4, 4);
        assert!((area(&c) - 16.0).abs() < 1e-3, "{}", area(&c)); // +1 -1 +1 = 1 inside
        // Negative and oversize coordinates are clipped to the image.
        assert!((area(&fill(&[rect(-10.0, -10.0, 100.0, 100.0)], 4, 4)) - 16.0).abs() < 1e-3);
        assert!((area(&fill(&[rect(-2.0, -2.0, 1.0, 1.0)], 4, 4)) - 1.0).abs() < 1e-3);
        assert_eq!(area(&fill(&[rect(10.0, 10.0, 12.0, 12.0)], 4, 4)), 0.0);
        assert_eq!(area(&fill(&[rect(-9.0, -9.0, -1.0, -1.0)], 4, 4)), 0.0);
        assert!((area(&fill(&[rect(3.5, 0.0, 1e9, 4.0)], 4, 4)) - 2.0).abs() < 1e-3);
        // NaN and infinite points are skipped; the good shape beside them still draws.
        let bad = vec![(f32::NAN, 0.0), (1.0, f32::NAN), (f32::INFINITY, 2.0), (f32::NEG_INFINITY, f32::INFINITY)];
        let c = fill(&[bad, rect(1.0, 1.0, 3.0, 3.0)], 4, 4);
        assert!(c.iter().all(|v| v.is_finite() && (0.0..=1.0).contains(v)));
        assert!((area(&c) - 4.0).abs() < 1e-3);
        // Degenerate input.
        assert!(fill(&[], 4, 4).iter().all(|&v| v == 0.0));
        assert!(fill(&[vec![(1.0, 1.0)]], 4, 4).iter().all(|&v| v == 0.0));
        assert!(fill(&[rect(0.0, 0.0, 1.0, 1.0)], 0, 5).is_empty());
        assert!(fill(&[rect(0.0, 0.0, 1.0, 1.0)], 5, -1).is_empty());
    }

    #[test]
    fn text_larger_than_its_square_is_clipped_not_fatal() {
        let l = layout(16, true); // a 12-pixel square
        let big = |x: f32, y: f32, w: f32, h: f32| vec![vec![(x, y), (x + w, y), (x + w, y + h), (x, y + h)]];
        // Taller and wider than the whole icon.
        let cov = text_coverage(&[(big(0.0, 0.0, 40.0, 40.0), 41.0)], &l).unwrap();
        assert_eq!(cov.len(), 16 * 16);
        assert!(cov[(12 * 16) as usize..].iter().all(|&c| c == 0), "nothing below the square");
        assert!(cov[..(12 * 16) as usize].iter().all(|&c| c == 255), "the square is all ink");
        // Wide only; and a huge advance; and a glyph with an infinite point (ignored, no panic).
        assert!(text_coverage(&[(big(0.0, 0.0, 100.0, 5.0), 1e9)], &l).is_some());
        let inf = vec![vec![(0.0, 0.0), (f32::INFINITY, 0.0), (0.0, 3.0)]];
        let _ = text_coverage(&[(inf, 4.0), (big(0.0, 0.0, 3.0, 5.0), 4.0)], &l);
        // The same at every icon size.
        for size in 12..=256 {
            for meter in [false, true] {
                let l = layout(size, meter);
                let cov = text_coverage(&[(big(-3.0, -3.0, 2.0 * size as f32, 2.0 * size as f32), 1.0)], &l).unwrap();
                assert_eq!(cov.len(), (size * size) as usize);
                assert!(cov[(l.square * size) as usize..].iter().all(|&c| c == 0));
            }
        }
    }

    #[test]
    fn boxes_are_filled_rounded_and_clipped() {
        let (w, h) = (20, 20);
        let mut px = vec![0u32; 400];
        let at = |px: &[u32], x: i32, y: i32| px[(y * w + x) as usize];
        fill_box(&mut px, (w, h), (2, 2, 12, 12), 4, false, 0xff8040);
        assert_eq!((at(&px, 8, 8), at(&px, 8, 2), at(&px, 2, 8)), (0xff8040, 0xff8040, 0xff8040));
        assert!(at(&px, 2, 2) != 0xff8040 && at(&px, 13, 13) != 0xff8040 && at(&px, 1, 8) == 0 && at(&px, 14, 8) == 0);
        let mut px = vec![0u32; 400];
        fill_box(&mut px, (w, h), (2, 2, 12, 12), 4, true, 0xff8040);
        assert!(at(&px, 2, 2) != 0xff8040 && at(&px, 2, 13) == 0xff8040 && at(&px, 13, 13) == 0xff8040);
        // Partly or wholly outside the picture, empty, or with a silly radius: no panic.
        for b in [(-5, -5, 12, 12), (15, 15, 50, 50), (100, 100, 5, 5), (3, 3, 0, 0), (3, 3, -2, -2), (3, 3, 1, 1)] {
            fill_box(&mut px, (w, h), b, 99, false, 1);
        }
    }
}
