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

fn inside_rounded(x: f32, y: f32, x0: f32, y0: f32, x1: f32, y1: f32, r: f32) -> bool {
    if x < x0 || x > x1 || y < y0 || y > y1 {
        return false;
    }
    let cx = x.clamp(x0 + r, x1 - r);
    let cy = y.clamp(y0 + r, y1 - r);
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
        if cb < 16 || at + cb > buf.len() {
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
    let mut out = vec![0f32; (w * h) as usize];
    let mut edges = Vec::new();
    for c in contours {
        for k in 0..c.len() {
            let (a, b) = (c[k], c[(k + 1) % c.len()]);
            if a.1 != b.1 {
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
    let (a, b) = (a.clamp(0.0, w), b.clamp(0.0, w));
    if b <= a {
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
        assert!(parse_outline(&buf[..buf.len() - 3]).len() <= 1);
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
}
