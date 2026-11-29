//! Drawing the tray icon and the menu's coloured dots, in plain Rust (no Windows code), so the
//! shapes are tested on any computer. Text is drawn by Windows and passed in as a coverage mask.

use crate::model::Icon;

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
    let h = if chars >= 2 { (s * 0.62).min(l.square as f32 * 0.95) } else { l.square as f32 * 0.8 };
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
}
