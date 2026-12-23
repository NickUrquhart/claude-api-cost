//! The report window, in the helper. It draws the page (page::layout) from the report the sandboxed
//! reader sent (already checked by report::decode), with plain GDI: no web view, no links, nothing
//! that reads a file or goes online.

use std::cell::RefCell;
use std::mem::{size_of, zeroed};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::ptr::{null, null_mut};

use windows_sys::Win32::Foundation::{HWND, LPARAM, LRESULT, POINT, RECT, SIZE, WPARAM};
use windows_sys::Win32::Graphics::Dwm::{DwmSetWindowAttribute, DWMWA_USE_IMMERSIVE_DARK_MODE};
use windows_sys::Win32::Graphics::Gdi::{
    BeginPaint, BitBlt, CreateCompatibleDC, CreateDIBSection, CreateFontW, DeleteDC, DeleteObject, DrawTextW, EndPaint,
    GdiFlush, GetMonitorInfoW, GetSysColor, GetTextExtentPoint32W, InvalidateRect, MonitorFromWindow, ScreenToClient,
    SelectObject, SetBkMode, SetTextColor, BITMAPINFO, BITMAPINFOHEADER, BI_RGB, CLEARTYPE_QUALITY, CLIP_DEFAULT_PRECIS,
    COLOR_GRAYTEXT, COLOR_HIGHLIGHT, COLOR_HOTLIGHT, COLOR_WINDOW, COLOR_WINDOWTEXT, DEFAULT_CHARSET, DEFAULT_PITCH,
    DIB_RGB_COLORS, DT_CENTER, DT_END_ELLIPSIS, DT_LEFT, DT_NOPREFIX, DT_RIGHT, DT_SINGLELINE, DT_VCENTER, FW_NORMAL,
    FW_SEMIBOLD, HDC, HFONT, MONITORINFO, MONITOR_DEFAULTTONEAREST, OUT_DEFAULT_PRECIS, PAINTSTRUCT, SRCCOPY, TRANSPARENT,
};
use windows_sys::Win32::System::LibraryLoader::GetModuleHandleW;
use windows_sys::Win32::System::Registry::{RegGetValueW, HKEY_CURRENT_USER, RRF_RT_REG_DWORD};
use windows_sys::Win32::UI::Accessibility::{HCF_HIGHCONTRASTON, HIGHCONTRASTW};
use windows_sys::Win32::UI::Controls::{SetScrollInfo, SetWindowTheme, WM_MOUSELEAVE};
use windows_sys::Win32::UI::HiDpi::{AdjustWindowRectExForDpi, GetDpiForWindow};
use windows_sys::Win32::UI::Input::KeyboardAndMouse::{
    GetKeyState, TrackMouseEvent, TME_LEAVE, TRACKMOUSEEVENT, VK_CONTROL, VK_DOWN, VK_END, VK_ESCAPE, VK_HOME, VK_NEXT,
    VK_PRIOR, VK_SPACE, VK_UP,
};
use windows_sys::Win32::UI::WindowsAndMessaging::{
    CreateWindowExW, DefWindowProcW, DestroyWindow, GetClientRect, GetCursorPos, GetScrollInfo, IsIconic, IsWindow, LoadCursorW,
    LoadIconW, RegisterClassW, SetCursor, SetForegroundWindow, SetWindowPos, ShowWindow, SystemParametersInfoW, CW_USEDEFAULT,
    HTCLIENT, IDC_ARROW, IDC_HAND, IDI_APPLICATION, MINMAXINFO, SB_BOTTOM, SB_LINEDOWN, SB_LINEUP, SB_PAGEDOWN, SB_PAGEUP,
    SB_THUMBPOSITION, SB_THUMBTRACK, SB_TOP, SB_VERT, SCROLLINFO, SIF_DISABLENOSCROLL, SIF_PAGE, SIF_POS, SIF_RANGE,
    SIF_TRACKPOS, SPI_GETHIGHCONTRAST, SPI_GETWHEELSCROLLLINES, SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOZORDER, SW_RESTORE, SW_SHOW,
    WHEEL_DELTA, WM_DESTROY, WM_DPICHANGED, WM_ERASEBKGND, WM_GETMINMAXINFO, WM_KEYDOWN, WM_LBUTTONUP, WM_MOUSEMOVE,
    WM_MOUSEWHEEL, WM_PAINT, WM_SETCURSOR, WM_SETTINGCHANGE, WM_SIZE, WM_SYSCOLORCHANGE, WM_VSCROLL, WNDCLASSW,
    WS_OVERLAPPEDWINDOW, WS_VSCROLL,
};

use super::util::wide;
use crate::page::{self, Align, Font, Hit, Op, Page, Palette, View};
use crate::raster;
use crate::report::Report;

const WAITING: &str = "The report appears here after the next refresh, within a minute.";
const STYLE: u32 = WS_OVERLAPPEDWINDOW | WS_VSCROLL;

/// The fonts at one scale, and a drawing context to measure text with. Freed when dropped.
struct Fonts {
    dc: HDC,
    fonts: Vec<HFONT>,
}

impl Fonts {
    fn new(dpi: u32) -> Fonts {
        let face = wide("Segoe UI");
        // SAFETY: plain GDI objects, owned here and freed in drop.
        unsafe {
            let dc = CreateCompatibleDC(null_mut());
            let fonts = Font::ALL.iter().map(|f| {
                let (px, bold) = f.spec();
                let weight = if bold { FW_SEMIBOLD } else { FW_NORMAL } as i32;
                CreateFontW(-(px * dpi as i32 / 96), 0, 0, 0, weight, 0, 0, 0, u32::from(DEFAULT_CHARSET), u32::from(OUT_DEFAULT_PRECIS),
                            u32::from(CLIP_DEFAULT_PRECIS), u32::from(CLEARTYPE_QUALITY), u32::from(DEFAULT_PITCH), face.as_ptr())
            }).collect();
            Fonts { dc, fonts }
        }
    }

    fn get(&self, f: Font) -> HFONT {
        Font::ALL.iter().position(|x| *x == f).and_then(|i| self.fonts.get(i).copied()).unwrap_or(null_mut())
    }

    fn measure(&self, f: Font, text: &str) -> i32 {
        let w: Vec<u16> = text.encode_utf16().collect();
        let mut size = SIZE { cx: 0, cy: 0 };
        // SAFETY: our own context and font; the length is the buffer's.
        unsafe {
            let old = SelectObject(self.dc, self.get(f));
            GetTextExtentPoint32W(self.dc, w.as_ptr(), w.len() as i32, &mut size);
            SelectObject(self.dc, old);
        }
        size.cx
    }
}

impl Drop for Fonts {
    fn drop(&mut self) {
        // SAFETY: created in `new`, and not selected into anything any more.
        unsafe {
            DeleteDC(self.dc);
            for f in &self.fonts {
                DeleteObject(*f);
            }
        }
    }
}

struct Window {
    hwnd: HWND,
    fonts: Fonts,
    palette: Palette,
    view: View,
    page: Page,
    height: i32,
    scroll: i32,
    tracking: bool,
}

#[derive(Default)]
struct State {
    report: Option<Report>,
    stale: Option<String>,
    window: Option<Window>,
}

thread_local! {
    static STATE: RefCell<State> = RefCell::new(State::default());
}

/// Skipped (None) if the window procedure was re-entered while the state is in use.
fn with<R>(f: impl FnOnce(&mut State) -> R) -> Option<R> {
    STATE.with(|s| s.try_borrow_mut().ok().map(|mut s| f(&mut s)))
}

fn with_window<R>(f: impl FnOnce(&mut Window) -> R) -> Option<R> {
    with(|s| s.window.as_mut().map(f)).flatten()
}

fn handle() -> Option<HWND> {
    with_window(|w| w.hwnd)
}

pub fn is_open() -> bool {
    handle().is_some()
}

/// A new report from the reader.
pub fn set_report(r: Report) {
    with(|s| s.report = Some(r));
    relayout();
}

/// The warning that the figures are old, or None.
pub fn set_stale(note: Option<String>) {
    if with(|s| std::mem::replace(&mut s.stale, note.clone()) != note) == Some(true) {
        relayout();
    }
}

/// Lay the page out again and redraw. Does nothing while the window is closed.
fn relayout() {
    let laid = with(|s| {
        let w = s.window.as_mut()?;
        let mut r = RECT { left: 0, top: 0, right: 0, bottom: 0 };
        // SAFETY: simple queries of our own window.
        unsafe {
            GetClientRect(w.hwnd, &mut r);
            let dpi = GetDpiForWindow(w.hwnd).max(96);
            if dpi != w.view.dpi {
                w.view.dpi = dpi;
                w.fonts = Fonts::new(dpi);
            }
        }
        (w.view.width, w.height) = (r.right.max(1), r.bottom.max(1));
        w.view.stale = s.stale.clone();
        w.page = match &s.report {
            Some(report) => page::layout(report, &w.view, &|f, t| w.fonts.measure(f, t)),
            None => Page::default(),
        };
        w.scroll = w.scroll.clamp(0, (w.page.height - w.height).max(0));
        Some((w.hwnd, w.page.height, w.height, w.scroll))
    });
    let Some(Some((hwnd, total, page, pos))) = laid else { return };
    let info = SCROLLINFO { cbSize: size_of::<SCROLLINFO>() as u32, fMask: SIF_RANGE | SIF_PAGE | SIF_POS | SIF_DISABLENOSCROLL,
                            nMin: 0, nMax: (total - 1).max(0), nPage: page as u32, nPos: pos, nTrackPos: 0 };
    // SAFETY: our own window; outside the borrow, as these can send it messages.
    unsafe {
        SetScrollInfo(hwnd, SB_VERT, &info, 1);
        InvalidateRect(hwnd, null(), 0);
    }
}

fn scroll_to(pos: impl FnOnce(&Window) -> i32) {
    let moved = with_window(|w| {
        let to = pos(w).clamp(0, (w.page.height - w.height).max(0));
        std::mem::replace(&mut w.scroll, to) != to
    });
    if moved == Some(true) {
        relayout();
    }
}

fn line(w: &Window) -> i32 {
    40 * w.view.dpi as i32 / 96
}

// ------------------------------------------------------------------ colours

fn system_colour(index: i32) -> u32 {
    // SAFETY: simple query. 0x00BBGGRR to 0xRRGGBB.
    let c = unsafe { GetSysColor(index) };
    (c & 0xff) << 16 | (c & 0xff00) | (c >> 16) & 0xff
}

fn palette() -> Palette {
    // SAFETY: queries into correctly sized local buffers.
    unsafe {
        let mut hc: HIGHCONTRASTW = zeroed();
        hc.cbSize = size_of::<HIGHCONTRASTW>() as u32;
        if SystemParametersInfoW(SPI_GETHIGHCONTRAST, hc.cbSize, (&raw mut hc).cast(), 0) != 0 && hc.dwFlags & HCF_HIGHCONTRASTON != 0 {
            let (back, text) = (system_colour(COLOR_WINDOW), system_colour(COLOR_WINDOWTEXT));
            return Palette { back, card: back, line: text, text, muted: text, accent: system_colour(COLOR_HIGHLIGHT),
                             accent_lit: system_colour(COLOR_HOTLIGHT), track: system_colour(COLOR_GRAYTEXT), warning: text };
        }
        let key = wide("Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize");
        let (mut light, mut size) = (1u32, 4u32);
        let read = RegGetValueW(HKEY_CURRENT_USER, key.as_ptr(), wide("AppsUseLightTheme").as_ptr(), RRF_RT_REG_DWORD, null_mut(),
                                (&raw mut light).cast(), &mut size);
        if read == 0 && light == 0 { page::DARK } else { page::LIGHT }
    }
}

/// The title bar and scroll bar follow the page's colours.
fn dress(hwnd: HWND, dark: bool) {
    let on = i32::from(dark);
    let theme = wide(if dark { "DarkMode_Explorer" } else { "Explorer" });
    // SAFETY: our own window; both calls are cosmetic and may fail on older versions of Windows.
    unsafe {
        DwmSetWindowAttribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE as u32, (&raw const on).cast(), 4);
        SetWindowTheme(hwnd, theme.as_ptr(), null());
    }
}

// ------------------------------------------------------------------ drawing

/// Draw the part of the page from `scroll` down into a bitmap `w` by `h`, and hand it to `show`.
fn draw(page: &Page, fonts: &Fonts, colours: &Palette, scroll: i32, (w, h): (i32, i32), show: impl FnOnce(HDC, &[u32])) {
    // SAFETY: a memory bitmap of exactly w * h pixels, freed below; GDI is flushed before the pixels are touched.
    unsafe {
        let mut bmi: BITMAPINFO = zeroed();
        bmi.bmiHeader = BITMAPINFOHEADER { biSize: size_of::<BITMAPINFOHEADER>() as u32, biWidth: w, biHeight: -h, biPlanes: 1,
                                           biBitCount: 32, biCompression: BI_RGB, ..zeroed() };
        let mut bits: *mut core::ffi::c_void = null_mut();
        let bmp = CreateDIBSection(null_mut(), &bmi, DIB_RGB_COLORS, &mut bits, null_mut(), 0);
        if bmp.is_null() || bits.is_null() {
            return;
        }
        let pixels = std::slice::from_raw_parts_mut(bits.cast::<u32>(), w as usize * h as usize);
        pixels.fill(colours.back);
        let visible = |op: &&Op| {
            let a = op.at();
            a.y < scroll + h && a.y + a.h > scroll
        };
        // No box ever covers a text, so all the boxes can go first.
        for op in page.ops.iter().filter(visible) {
            if let Op::Box { at, radius, flat_base, fill, border } = op {
                let y = at.y - scroll;
                if let Some(b) = border {
                    raster::fill_box(pixels, (w, h), (at.x, y, at.w, at.h), *radius, *flat_base, colours.of(*b));
                    raster::fill_box(pixels, (w, h), (at.x + 1, y + 1, at.w - 2, at.h - 2), radius - 1, *flat_base, colours.of(*fill));
                } else {
                    raster::fill_box(pixels, (w, h), (at.x, y, at.w, at.h), *radius, *flat_base, colours.of(*fill));
                }
            }
        }
        let dc = CreateCompatibleDC(null_mut());
        let old_bmp = SelectObject(dc, bmp);
        SetBkMode(dc, TRANSPARENT as _);
        let old_font = SelectObject(dc, fonts.get(Font::Body));
        for op in page.ops.iter().filter(visible) {
            if let Op::Text { at, font, ink, align, text } = op {
                let c = colours.of(*ink);
                SelectObject(dc, fonts.get(*font));
                SetTextColor(dc, (c & 0xff) << 16 | (c & 0xff00) | c >> 16);
                let side = match align {
                    Align::Left => DT_LEFT,
                    Align::Centre => DT_CENTER,
                    Align::Right => DT_RIGHT,
                };
                let mut r = RECT { left: at.x, top: at.y - scroll, right: at.x + at.w, bottom: at.y - scroll + at.h };
                let t: Vec<u16> = text.encode_utf16().collect();
                DrawTextW(dc, t.as_ptr(), t.len() as i32, &mut r, side | DT_SINGLELINE | DT_VCENTER | DT_NOPREFIX | DT_END_ELLIPSIS);
            }
        }
        GdiFlush();
        show(dc, pixels);
        SelectObject(dc, old_font);
        SelectObject(dc, old_bmp);
        DeleteDC(dc);
        DeleteObject(bmp);
    }
}

unsafe fn paint(hwnd: HWND) {
    let mut ps: PAINTSTRUCT = zeroed();
    let dc = BeginPaint(hwnd, &mut ps);
    with_window(|w| {
        let size = (w.view.width, w.height);
        let blank;
        let page = if w.page.ops.is_empty() {
            let text = w.view.stale.clone().unwrap_or_else(|| WAITING.into());
            let at = page::Rect { x: 0, y: 0, w: size.0, h: size.1 };
            let below = page::Rect { y: 24 * w.view.dpi as i32 / 96, ..at };
            let line = |at, text| Op::Text { at, font: Font::Body, ink: page::Ink::Muted, align: Align::Centre, text };
            let mut ops = vec![line(at, text)];
            if w.view.stale.is_some() {
                ops.push(line(below, "For a page in the browser instead: claude-api-cost start --no-menubar".into()));
            }
            blank = Page { ops, ..Page::default() };
            &blank
        } else {
            &w.page
        };
        draw(page, &w.fonts, &w.palette, w.scroll, size, |from, _| {
            BitBlt(dc, 0, 0, size.0, size.1, from, 0, 0, SRCCOPY);
        });
    });
    EndPaint(hwnd, &ps);
}

// ------------------------------------------------------------------ the window

/// Show the report, in the one window there is.
pub fn show() {
    // SAFETY: standard window calls on our own window.
    unsafe {
        let hwnd = match handle() {
            Some(h) if IsWindow(h) != 0 => h,
            _ => match create() {
                Some(h) => h,
                None => return,
            },
        };
        relayout();
        ShowWindow(hwnd, if IsIconic(hwnd) != 0 { SW_RESTORE } else { SW_SHOW });
        SetForegroundWindow(hwnd);
    }
}

unsafe fn create() -> Option<HWND> {
    let class = wide("ClaudeApiCostReport");
    let hinst = GetModuleHandleW(null());
    // The program's own icon (build.rs); a test build has none.
    let own = LoadIconW(hinst, 1 as _);
    let icon = if own.is_null() { LoadIconW(null_mut(), IDI_APPLICATION) } else { own };
    let wc = WNDCLASSW { lpfnWndProc: Some(wndproc), hInstance: hinst, lpszClassName: class.as_ptr(), hCursor: LoadCursorW(null_mut(), IDC_ARROW),
                         hIcon: icon, ..zeroed() };
    RegisterClassW(&wc); // fails harmlessly the second time
    let title = wide("Claude API Cost");
    let hwnd = CreateWindowExW(0, class.as_ptr(), title.as_ptr(), STYLE, CW_USEDEFAULT, CW_USEDEFAULT, 980, 800, null_mut(), null_mut(), hinst, null());
    if hwnd.is_null() {
        return None;
    }
    let dpi = GetDpiForWindow(hwnd).max(96);
    // A comfortable size at this monitor's scale, within its working area.
    let mut mi: MONITORINFO = zeroed();
    mi.cbSize = size_of::<MONITORINFO>() as u32;
    let (mut w, mut h) = (980 * dpi as i32 / 96, 800 * dpi as i32 / 96);
    if GetMonitorInfoW(MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST), &mut mi) != 0 {
        w = w.min(mi.rcWork.right - mi.rcWork.left);
        h = h.min((mi.rcWork.bottom - mi.rcWork.top) * 9 / 10);
    }
    SetWindowPos(hwnd, null_mut(), 0, 0, w, h, SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE);
    let palette = palette();
    let window = Window { hwnd, fonts: Fonts::new(dpi), palette, view: View { dpi, ..View::default() }, page: Page::default(), height: 1,
                          scroll: 0, tracking: false };
    with(|s| s.window = Some(window))?;
    dress(hwnd, palette == page::DARK);
    Some(hwnd)
}

fn hover(hit: Option<Hit>) {
    if with_window(|w| std::mem::replace(&mut w.view.hover, hit) != hit) == Some(true) {
        relayout();
    }
}

fn point(lparam: LPARAM) -> (i32, i32) {
    (i32::from(lparam as u16 as i16), i32::from((lparam >> 16) as u16 as i16))
}

/// A panic must not cross into Windows: treat the message as unhandled and carry on (as tray::wndproc).
unsafe extern "system" fn wndproc(hwnd: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    match catch_unwind(AssertUnwindSafe(|| handle_message(hwnd, msg, wparam, lparam))) {
        Ok(Some(r)) => r,
        _ => DefWindowProcW(hwnd, msg, wparam, lparam),
    }
}

/// None: leave it to Windows.
unsafe fn handle_message(hwnd: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM) -> Option<LRESULT> {
    match msg {
        WM_PAINT => paint(hwnd),
        WM_ERASEBKGND => return Some(1), // the whole window is painted every time
        WM_SIZE => relayout(),
        WM_DPICHANGED => {
            // SAFETY: Windows passes the rectangle it suggests at the new scale.
            let r = &*(lparam as *const RECT);
            SetWindowPos(hwnd, null_mut(), r.left, r.top, r.right - r.left, r.bottom - r.top, SWP_NOZORDER | SWP_NOACTIVATE);
            relayout();
        }
        WM_GETMINMAXINFO => {
            let dpi = GetDpiForWindow(hwnd).max(96);
            let mut r = RECT { left: 0, top: 0, right: page::MIN_WIDTH * dpi as i32 / 96, bottom: 360 * dpi as i32 / 96 };
            AdjustWindowRectExForDpi(&mut r, STYLE, 0, 0, dpi);
            // SAFETY: Windows passes the structure to fill in.
            let m = &mut *(lparam as *mut MINMAXINFO);
            m.ptMinTrackSize = POINT { x: r.right - r.left + 24 * dpi as i32 / 96, y: r.bottom - r.top }; // and the scroll bar
        }
        WM_VSCROLL => {
            let mut info: SCROLLINFO = zeroed();
            info.cbSize = size_of::<SCROLLINFO>() as u32;
            info.fMask = SIF_TRACKPOS;
            GetScrollInfo(hwnd, SB_VERT, &mut info);
            scroll_to(|w| match (wparam & 0xffff) as i32 {
                SB_LINEUP => w.scroll - line(w),
                SB_LINEDOWN => w.scroll + line(w),
                SB_PAGEUP => w.scroll - w.height * 9 / 10,
                SB_PAGEDOWN => w.scroll + w.height * 9 / 10,
                SB_THUMBTRACK | SB_THUMBPOSITION => info.nTrackPos,
                SB_TOP => 0,
                SB_BOTTOM => i32::MAX,
                _ => w.scroll,
            });
        }
        WM_MOUSEWHEEL => {
            if wparam & 0x8 != 0 {
                return None; // Ctrl+wheel is not scrolling
            }
            let mut lines = 3u32;
            SystemParametersInfoW(SPI_GETWHEELSCROLLLINES, 0, (&raw mut lines).cast(), 0);
            let turn = i32::from((wparam >> 16) as u16 as i16);
            scroll_to(|w| {
                // A setting of "one screen at a time" is a huge number. Small turns (touchpads) scroll in proportion.
                let notch = if lines > 100 { w.height * 9 / 10 } else { lines as i32 * line(w) * 2 / 3 };
                w.scroll - turn * notch / WHEEL_DELTA as i32
            });
        }
        WM_KEYDOWN => match wparam as u16 {
            VK_UP => scroll_to(|w| w.scroll - line(w)),
            VK_DOWN => scroll_to(|w| w.scroll + line(w)),
            VK_PRIOR => scroll_to(|w| w.scroll - w.height * 9 / 10),
            VK_NEXT => scroll_to(|w| w.scroll + w.height * 9 / 10),
            VK_HOME => scroll_to(|_| 0),
            VK_END => scroll_to(|_| i32::MAX),
            VK_SPACE => {
                // The keyboard's way to the daily figures: all of them at once.
                with_window(|w| {
                    let open = !w.view.daily.iter().any(|d| *d);
                    w.view.daily = vec![open; 64];
                });
                relayout();
            }
            VK_ESCAPE => {
                DestroyWindow(hwnd);
            }
            0x57 if GetKeyState(i32::from(VK_CONTROL)) < 0 => {
                DestroyWindow(hwnd); // Ctrl+W
            }
            _ => return None,
        },
        WM_MOUSEMOVE => {
            let (x, y) = point(lparam);
            let hit = with_window(|w| {
                if !std::mem::replace(&mut w.tracking, true) {
                    let mut t = TRACKMOUSEEVENT { cbSize: size_of::<TRACKMOUSEEVENT>() as u32, dwFlags: TME_LEAVE, hwndTrack: hwnd, dwHoverTime: 0 };
                    TrackMouseEvent(&mut t);
                }
                w.page.hit(x, y + w.scroll)
            });
            hover(hit.flatten());
        }
        WM_MOUSELEAVE => {
            with_window(|w| w.tracking = false);
            hover(None);
        }
        WM_SETCURSOR if (lparam & 0xffff) as u32 == HTCLIENT => {
            let mut p = POINT { x: 0, y: 0 };
            GetCursorPos(&mut p);
            ScreenToClient(hwnd, &mut p);
            let link = with_window(|w| matches!(w.page.hit(p.x, p.y + w.scroll), Some(Hit::Daily(_)))) == Some(true);
            SetCursor(LoadCursorW(null_mut(), if link { IDC_HAND } else { IDC_ARROW }));
            return Some(1);
        }
        WM_LBUTTONUP => {
            let (x, y) = point(lparam);
            let changed = with_window(|w| match w.page.hit(x, y + w.scroll) {
                Some(Hit::Daily(i)) => {
                    if w.view.daily.len() <= i {
                        w.view.daily.resize(i + 1, false);
                    }
                    w.view.daily[i] = !w.view.daily[i];
                    true
                }
                _ => false,
            });
            if changed == Some(true) {
                relayout();
            }
        }
        WM_SETTINGCHANGE | WM_SYSCOLORCHANGE => {
            let new = palette();
            if with_window(|w| std::mem::replace(&mut w.palette, new) != new) == Some(true) {
                dress(hwnd, new == page::DARK);
                relayout();
            }
            return None;
        }
        WM_DESTROY => {
            with(|s| s.window = None);
        }
        _ => return None,
    }
    Some(0)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::report::tests::sample;

    /// The real fonts: every figure and heading fits its box. With REPORT_PREVIEW set to a folder, also
    /// saves pictures of the page there.
    #[test]
    fn draws_the_sample_report_with_nothing_cut_short() {
        for (name, dpi, width, colours) in [("light", 96, 980, page::LIGHT), ("dark", 144, 1470, page::DARK), ("narrow", 96, page::MIN_WIDTH, page::LIGHT)] {
            let fonts = Fonts::new(dpi);
            let view = View { width, dpi, daily: vec![true], hover: Some(Hit::Day(0, 4)), stale: None };
            let page = page::layout(&sample(), &view, &|f, t| fonts.measure(f, t));
            for op in &page.ops {
                if let Op::Text { at, font, text, align, .. } = op {
                    let name = *align == Align::Left && *font == Font::Strong; // project and model names may be cut
                    assert!(name || fonts.measure(*font, text) <= at.w, "{text:?} needs {} in {at:?}", fonts.measure(*font, text));
                }
            }
            let mut picture = Vec::new();
            draw(&page, &fonts, &colours, 0, (width, page.height), |_, px| picture = px.to_vec());
            assert_eq!(picture.len(), width as usize * page.height as usize);
            let accent = picture.iter().filter(|p| **p & 0xff_ffff == colours.accent).count();
            assert!(accent > 5_000, "{name}: the bars are drawn ({accent})");
            let Some(folder) = std::env::var_os("REPORT_PREVIEW") else { continue };
            let mut bmp = b"BM".to_vec();
            for v in [54 + picture.len() as u32 * 4, 0, 54, 40, width as u32, (-page.height) as u32, 1 | 32 << 16, 0, 0, 0, 0, 0, 0] {
                bmp.extend_from_slice(&v.to_le_bytes());
            }
            picture.iter().for_each(|p| bmp.extend_from_slice(&(p | 0xff00_0000).to_le_bytes()));
            std::fs::write(std::path::Path::new(&folder).join(format!("report-{name}.bmp")), bmp).unwrap();
        }
    }

    #[test]
    fn opens_updates_and_closes() {
        assert!(!is_open());
        // SAFETY: a real window on this thread, never shown.
        let hwnd = unsafe { create() }.unwrap();
        relayout();
        assert!(is_open() && with_window(|w| w.page.ops.is_empty()) == Some(true));
        set_report(sample());
        assert!(with_window(|w| w.page.height > 1500 && w.page.ops.len() > 100) == Some(true));
        scroll_to(|_| i32::MAX);
        let end = with_window(|w| (w.scroll, w.page.height - w.height)).unwrap();
        assert!(end.0 == end.1 && end.0 > 0);
        set_stale(Some("Not updated since 09:00".into()));
        assert!(with_window(|w| w.view.stale.is_some()) == Some(true));
        unsafe { DestroyWindow(hwnd) };
        assert!(!is_open());
    }
}
