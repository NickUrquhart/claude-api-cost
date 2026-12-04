//! The notification-area icon and its menu, in the helper. It shows the display text the reader
//! sends (already checked by frame::decode) and opens the report. It reads no data files.

use std::cell::RefCell;
use std::mem::{size_of, zeroed};
use std::path::{Path, PathBuf};
use std::ptr::{null, null_mut};
use std::sync::Mutex;

use windows_sys::Win32::Foundation::{GetLastError, HWND, LPARAM, LRESULT, RECT, TRUE, WPARAM};
use windows_sys::Win32::Graphics::Gdi::{
    CreateBitmap, CreateCompatibleDC, CreateDIBSection, CreateFontW, DeleteDC, DeleteObject, DrawTextW, GdiFlush,
    SelectObject, SetBkMode, SetTextColor, ANTIALIASED_QUALITY, BITMAPINFO, BITMAPINFOHEADER, BI_RGB,
    CLIP_DEFAULT_PRECIS, DEFAULT_CHARSET, DEFAULT_PITCH, DIB_RGB_COLORS, DT_CENTER, DT_NOPREFIX, DT_SINGLELINE,
    DT_VCENTER, FW_SEMIBOLD, GDI_ERROR, GetGlyphOutlineW, FIXED, GGO_NATIVE, GLYPHMETRICS, HBITMAP, HDC, MAT2,
    OUT_DEFAULT_PRECIS, TRANSPARENT,
};
use windows_sys::Win32::System::LibraryLoader::GetModuleHandleW;
use windows_sys::Win32::UI::HiDpi::{
    GetDpiForSystem, GetDpiForWindow, GetSystemMetricsForDpi, SetProcessDpiAwarenessContext, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
};
use windows_sys::Win32::UI::Shell::{
    ShellExecuteW, Shell_NotifyIconW, NIF_ICON, NIF_MESSAGE, NIF_SHOWTIP, NIF_TIP, NIM_ADD, NIM_DELETE, NIM_MODIFY,
    NIM_SETVERSION, NIN_SELECT, NOTIFYICONDATAW, NOTIFYICON_VERSION_4,
};
use windows_sys::Win32::UI::WindowsAndMessaging::{
    AppendMenuW, CreateIconIndirect, CreatePopupMenu, CreateWindowExW, DefWindowProcW, DestroyIcon, DestroyMenu,
    DestroyWindow, DispatchMessageW, FindWindowW, GetMenuItemCount, GetMessageW, InsertMenuItemW, LoadIconW, PostMessageW,
    PostQuitMessage, RegisterClassW, RegisterWindowMessageW, SetForegroundWindow, TrackPopupMenu, TranslateMessage,
    HICON, ICONINFO, IDI_APPLICATION, MENUITEMINFOW, MFS_DISABLED, MFS_ENABLED, MFT_STRING, MF_SEPARATOR, MF_STRING,
    MIIM_BITMAP, MIIM_FTYPE, MIIM_ID, MIIM_STATE, MIIM_STRING, MSG, SM_CXMENUCHECK, SM_CXSMICON, SW_SHOWNORMAL,
    TPM_NONOTIFY, TPM_RETURNCMD, TPM_RIGHTBUTTON, WM_APP, WM_CONTEXTMENU, WM_DESTROY, WM_NULL, WNDCLASSW,
    WS_OVERLAPPED,
};

use super::util::{copy_wide, wide, REPORT};
use crate::frame::Display;
use crate::model::Icon;
use crate::raster;

const WM_TRAY: u32 = WM_APP + 1;
const WM_DISPLAY: u32 = WM_APP + 2;
const NIN_KEYSELECT: u32 = NIN_SELECT | 1;
const ID_OPEN: u32 = 1;
const ID_QUIT: u32 = 2;
const ID_INFO: u32 = 100;
const ICON_ID: u32 = 1;
const UPDATE_TIMER: usize = 2;
const UPDATE_EVERY_MS: u32 = 60_000;

struct App {
    hwnd: HWND,
    dir: PathBuf,
    /// This program as started, and the file it was started from.
    exe: PathBuf,
    exe_id: Option<(u32, u64)>,
    display: Display,
    icon: Option<(Icon, i32, HICON)>,
    tip: String,
    taskbar_created: u32,
    added: bool,
}

thread_local! {
    static APP: RefCell<Option<App>> = const { RefCell::new(None) };
}

/// The latest display from the reader thread, picked up by the window on WM_DISPLAY.
static PENDING: Mutex<Option<Display>> = Mutex::new(None);

fn with_app<R>(f: impl FnOnce(&mut App) -> R) -> Option<R> {
    APP.with(|a| a.try_borrow_mut().ok().and_then(|mut a| a.as_mut().map(f)))
}

/// The single-instance mutex, released when handing over to an updated build.
static SINGLE: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);

pub fn hold_single_instance(h: windows_sys::Win32::Foundation::HANDLE) {
    SINGLE.store(h as usize, std::sync::atomic::Ordering::SeqCst);
}

/// (volume, file index): which file a path is, even after the file is renamed.
fn file_id(path: &Path) -> Option<(u32, u64)> {
    use windows_sys::Win32::Storage::FileSystem::{
        CreateFileW, GetFileInformationByHandle, BY_HANDLE_FILE_INFORMATION, FILE_ATTRIBUTE_NORMAL, FILE_SHARE_DELETE,
        FILE_SHARE_READ, FILE_SHARE_WRITE, OPEN_EXISTING,
    };
    let p = wide(path);
    // SAFETY: opening for no access at all, just to identify the file; closed below.
    unsafe {
        let h = CreateFileW(p.as_ptr(), 0, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, null(), OPEN_EXISTING,
                            FILE_ATTRIBUTE_NORMAL, null_mut());
        if h == windows_sys::Win32::Foundation::INVALID_HANDLE_VALUE {
            return None;
        }
        let mut info: BY_HANDLE_FILE_INFORMATION = zeroed();
        let ok = GetFileInformationByHandle(h, &mut info) != 0;
        windows_sys::Win32::Foundation::CloseHandle(h);
        ok.then(|| (info.dwVolumeSerialNumber, u64::from(info.nFileIndexHigh) << 32 | u64::from(info.nFileIndexLow)))
    }
}

/// After `scoop update`, claude-api-cost moves this program aside and puts the new build in its
/// place. Start the new build and end this one.
fn hand_over_if_updated(app: &App) -> bool {
    let now = file_id(&app.exe);
    if now.is_none() || now == app.exe_id {
        return false;
    }
    use windows_sys::Win32::System::Threading::{CreateProcessW, PROCESS_INFORMATION, STARTUPINFOW};
    let exe = wide(&app.exe);
    let mut cmd = wide(format!("\"{}\"", app.exe.display()));
    let cwd = wide(&app.dir);
    // SAFETY: releases our mutex so the new build can take it, then starts it.
    unsafe {
        let m = SINGLE.swap(0, std::sync::atomic::Ordering::SeqCst);
        if m != 0 {
            windows_sys::Win32::Foundation::CloseHandle(m as _);
        }
        let mut si: STARTUPINFOW = zeroed();
        si.cb = size_of::<STARTUPINFOW>() as u32;
        let mut pi: PROCESS_INFORMATION = zeroed();
        if CreateProcessW(exe.as_ptr(), cmd.as_mut_ptr(), null(), null(), 0, 0, null(), cwd.as_ptr(), &si, &mut pi) == 0 {
            return false;
        }
        windows_sys::Win32::Foundation::CloseHandle(pi.hThread);
        windows_sys::Win32::Foundation::CloseHandle(pi.hProcess);
    }
    true
}

/// From any thread: show this next.
pub fn post(hwnd: isize, d: Display) {
    if let Ok(mut p) = PENDING.lock() {
        *p = Some(d);
    }
    // SAFETY: posting to our own window; harmless if it has gone.
    unsafe { PostMessageW(hwnd as HWND, WM_DISPLAY, 0, 0) };
}

// ------------------------------------------------------------------ drawing

/// The size the taskbar shows the icon at: its own scale, which can differ from the one Windows
/// started with (scale changed since signing in), so Windows needn't stretch the icon and blur it.
fn icon_size() -> i32 {
    // SAFETY: simple window and metric queries.
    unsafe {
        let taskbar = FindWindowW(wide("Shell_TrayWnd").as_ptr(), null());
        let dpi = if taskbar.is_null() { 0 } else { GetDpiForWindow(taskbar) };
        GetSystemMetricsForDpi(SM_CXSMICON, if dpi == 0 { GetDpiForSystem() } else { dpi })
    }
    .clamp(16, 64)
}

/// A top-down 32-bit DIB section; returns (bitmap, pixel pointer).
unsafe fn dib(size: i32) -> Option<(HBITMAP, *mut u32)> {
    let mut bmi: BITMAPINFO = zeroed();
    bmi.bmiHeader = BITMAPINFOHEADER {
        biSize: size_of::<BITMAPINFOHEADER>() as u32,
        biWidth: size,
        biHeight: -size,
        biPlanes: 1,
        biBitCount: 32,
        biCompression: BI_RGB,
        ..zeroed()
    };
    let mut bits: *mut core::ffi::c_void = null_mut();
    let bmp = CreateDIBSection(null_mut(), &bmi, DIB_RGB_COLORS, &mut bits, null_mut(), 0);
    (!bmp.is_null() && !bits.is_null()).then_some((bmp, bits.cast()))
}

/// The number's coverage mask, in Segoe UI Semibold. Windows fits each glyph's outline to the
/// pixel grid at this size and the outline is filled and smoothed here (raster::text_coverage):
/// Windows' own smoothing is off for this font at icon sizes, which leaves hard, heavy steps.
unsafe fn text_mask(text: &str, l: &raster::Layout) -> Vec<u8> {
    let dc = CreateCompatibleDC(null_mut());
    let face = wide("Segoe UI");
    let font = CreateFontW(-raster::font_px(l, text.chars().count()), 0, 0, 0, FW_SEMIBOLD as i32, 0, 0, 0,
                           u32::from(DEFAULT_CHARSET), u32::from(OUT_DEFAULT_PRECIS), u32::from(CLIP_DEFAULT_PRECIS),
                           u32::from(ANTIALIASED_QUALITY), u32::from(DEFAULT_PITCH), face.as_ptr());
    let old_font = SelectObject(dc, font);
    let mask = match outlines(dc, text).and_then(|g| raster::text_coverage(&g, l)) {
        Some(mask) => mask,
        None => drawn_text(dc, text, l),
    };
    SelectObject(dc, old_font);
    DeleteObject(font);
    DeleteDC(dc);
    mask
}

/// Each character's outline as fitted to the pixel grid, with its advance, in the font selected
/// into `dc`.
unsafe fn outlines(dc: HDC, text: &str) -> Option<Vec<raster::Glyph>> {
    let (one, zero) = (FIXED { fract: 0, value: 1 }, FIXED { fract: 0, value: 0 });
    let identity = MAT2 { eM11: one, eM12: zero, eM21: zero, eM22: one };
    let mut glyphs = Vec::new();
    for ch in text.chars() {
        let mut gm: GLYPHMETRICS = zeroed();
        let n = GetGlyphOutlineW(dc, ch as u32, GGO_NATIVE, &mut gm, 0, null_mut(), &identity);
        if n == GDI_ERROR as u32 || n > 1 << 20 {
            return None;
        }
        let mut buf = vec![0u8; n as usize];
        if n > 0 && GetGlyphOutlineW(dc, ch as u32, GGO_NATIVE, &mut gm, n, buf.as_mut_ptr().cast(), &identity) != n {
            return None;
        }
        glyphs.push((raster::parse_outline(&buf), f32::from(gm.gmCellIncX)));
    }
    Some(glyphs)
}

/// Fallback: the text as Windows draws it.
unsafe fn drawn_text(dc: HDC, text: &str, l: &raster::Layout) -> Vec<u8> {
    let s = l.size;
    let mut mask = vec![0u8; (s * s) as usize];
    let Some((bmp, bits)) = dib(s) else { return mask };
    let old_bmp = SelectObject(dc, bmp);
    SetBkMode(dc, TRANSPARENT as _);
    SetTextColor(dc, 0x00ff_ffff);
    // A dash sits low in its line; lift it to the middle like the digits.
    let lift = if text == "–" { l.square / 6 } else { 0 };
    let mut rect = RECT { left: 0, top: -lift, right: s, bottom: l.square - lift };
    let w: Vec<u16> = text.encode_utf16().collect();
    DrawTextW(dc, w.as_ptr(), w.len() as i32, &mut rect, DT_CENTER | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX);
    GdiFlush();
    let px = std::slice::from_raw_parts(bits, (s * s) as usize);
    for (m, p) in mask.iter_mut().zip(px) {
        *m = ((p >> 16) & 0xff).max(p & 0xff) as u8;
    }
    SelectObject(dc, old_bmp);
    DeleteObject(bmp);
    mask
}

unsafe fn bitmap_from(pixels: &[u32], size: i32) -> HBITMAP {
    let Some((bmp, bits)) = dib(size) else { return null_mut() };
    std::ptr::copy_nonoverlapping(pixels.as_ptr(), bits, pixels.len().min((size * size) as usize));
    bmp
}

unsafe fn make_icon(spec: &Icon, size: i32) -> HICON {
    let l = raster::layout(size, spec.meter.is_some());
    let mask = text_mask(&spec.text, &l);
    let colour = bitmap_from(&raster::icon_pixels(spec, &l, &mask), l.size);
    let zeros = vec![0u8; ((l.size + 15) / 16 * 2 * l.size) as usize];
    let and_mask = CreateBitmap(l.size, l.size, 1, 1, zeros.as_ptr().cast());
    let info = ICONINFO { fIcon: TRUE, xHotspot: 0, yHotspot: 0, hbmMask: and_mask, hbmColor: colour };
    let icon = CreateIconIndirect(&info);
    DeleteObject(colour);
    DeleteObject(and_mask);
    icon
}

// ------------------------------------------------------------------ the icon

fn notify_data(hwnd: HWND) -> NOTIFYICONDATAW {
    // SAFETY: plain struct.
    let mut nid: NOTIFYICONDATAW = unsafe { zeroed() };
    nid.cbSize = size_of::<NOTIFYICONDATAW>() as u32;
    nid.hWnd = hwnd;
    nid.uID = ICON_ID;
    nid
}

fn apply(app: &mut App) {
    let spec = app.display.icon();
    let size = icon_size();
    let tip = app.display.tooltip();
    let icon_changed = !matches!(&app.icon, Some((s, z, _)) if *s == spec && *z == size);
    if !icon_changed && tip == app.tip && app.added {
        return;
    }
    let mut nid = notify_data(app.hwnd);
    nid.uFlags = NIF_ICON | NIF_TIP | NIF_SHOWTIP | NIF_MESSAGE;
    nid.uCallbackMessage = WM_TRAY;
    // SAFETY: icon handles are owned here and destroyed once replaced.
    unsafe {
        let old = if icon_changed {
            let h = make_icon(&spec, size);
            app.icon.replace((spec, size, h)).map(|(_, _, h)| h)
        } else {
            None
        };
        nid.hIcon = app.icon.as_ref().map_or(null_mut(), |(_, _, h)| *h);
        copy_wide(&mut nid.szTip, &tip);
        if !app.added || Shell_NotifyIconW(NIM_MODIFY, &nid) == 0 {
            app.added = Shell_NotifyIconW(NIM_ADD, &nid) != 0;
            if app.added {
                nid.Anonymous.uVersion = NOTIFYICON_VERSION_4;
                Shell_NotifyIconW(NIM_SETVERSION, &nid);
            }
        }
        if let Some(h) = old {
            DestroyIcon(h);
        }
    }
    app.tip = tip;
}

/// Self-test: can this process add an icon to the notification area?
pub fn probe() -> Result<String, String> {
    // SAFETY: a throwaway hidden window and icon, removed before returning.
    unsafe {
        let class = wide("ClaudeApiCostProbe");
        let hinst = GetModuleHandleW(null());
        let wc = WNDCLASSW { lpfnWndProc: Some(DefWindowProcW), hInstance: hinst, lpszClassName: class.as_ptr(), ..zeroed() };
        RegisterClassW(&wc);
        let hwnd = CreateWindowExW(0, class.as_ptr(), class.as_ptr(), WS_OVERLAPPED, 0, 0, 0, 0, null_mut(), null_mut(),
                                   hinst, null());
        if hwnd.is_null() {
            return Err(format!("could not create a window (error {})", GetLastError()));
        }
        let mut nid = notify_data(hwnd);
        nid.uID = 99;
        nid.uFlags = NIF_ICON | NIF_TIP;
        nid.hIcon = LoadIconW(null_mut(), IDI_APPLICATION);
        copy_wide(&mut nid.szTip, "claude-api-cost self-test");
        let added = Shell_NotifyIconW(NIM_ADD, &nid) != 0;
        let err = GetLastError();
        if added {
            Shell_NotifyIconW(NIM_DELETE, &nid);
        }
        DestroyWindow(hwnd);
        if added { Ok("yes".into()) } else { Err(format!("Windows refused (error {err})")) }
    }
}

// ------------------------------------------------------------------ the menu

fn open_report(dir: &Path) {
    let report = dir.join(REPORT);
    if !report.is_file() {
        return;
    }
    let (verb, file) = (wide("open"), wide(&report));
    // SAFETY: valid strings; opens the report (a fixed file) in the default browser.
    unsafe { ShellExecuteW(null_mut(), verb.as_ptr(), file.as_ptr(), null(), null(), SW_SHOWNORMAL) };
}

fn show_menu(hwnd: HWND, x: i32, y: i32) {
    let Some((lines, dir)) = with_app(|app| (app.display.lines.clone(), app.dir.clone())) else { return };
    // SAFETY: metric query.
    let dot = unsafe { GetSystemMetricsForDpi(SM_CXMENUCHECK, GetDpiForSystem()) }.clamp(12, 64);

    // SAFETY: a popup menu and its bitmaps, all destroyed before returning.
    unsafe {
        let menu = CreatePopupMenu();
        let mut bitmaps = Vec::new();
        let mut texts = Vec::new();
        for (i, line) in lines.iter().enumerate() {
            if line.separator_before {
                AppendMenuW(menu, MF_SEPARATOR, 0, null());
            }
            texts.push(wide(line.text.replace('&', "&&"))); // & marks a keyboard shortcut in menus
            let mut mii: MENUITEMINFOW = zeroed();
            mii.cbSize = size_of::<MENUITEMINFOW>() as u32;
            mii.fMask = MIIM_STRING | MIIM_ID | MIIM_STATE | MIIM_FTYPE;
            mii.fType = MFT_STRING;
            mii.fState = if line.primary { MFS_ENABLED } else { MFS_DISABLED };
            mii.wID = ID_INFO + i as u32;
            mii.dwTypeData = texts.last_mut().map_or(null_mut(), |t| t.as_mut_ptr());
            if let Some(band) = line.band {
                let bmp = bitmap_from(&raster::dot_pixels(band.fill(), dot), dot);
                if !bmp.is_null() {
                    mii.fMask |= MIIM_BITMAP;
                    mii.hbmpItem = bmp;
                    bitmaps.push(bmp);
                }
            }
            InsertMenuItemW(menu, GetMenuItemCount(menu) as u32, TRUE, &mii);
        }
        AppendMenuW(menu, MF_SEPARATOR, 0, null());
        let open = wide("Open Report");
        let quit = wide("Quit");
        AppendMenuW(menu, MF_STRING, ID_OPEN as usize, open.as_ptr());
        AppendMenuW(menu, MF_STRING, ID_QUIT as usize, quit.as_ptr());

        SetForegroundWindow(hwnd);
        let cmd = TrackPopupMenu(menu, TPM_RETURNCMD | TPM_RIGHTBUTTON | TPM_NONOTIFY, x, y, 0, hwnd, null()) as u32;
        PostMessageW(hwnd, WM_NULL, 0, 0);
        DestroyMenu(menu);
        for b in bitmaps {
            DeleteObject(b);
        }
        match cmd {
            ID_OPEN => open_report(&dir),
            ID_QUIT => {
                DestroyWindow(hwnd);
            }
            _ => {}
        }
    }
}

// ------------------------------------------------------------------ window

unsafe extern "system" fn wndproc(hwnd: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    match msg {
        WM_TRAY => {
            let event = (lparam as u32) & 0xffff;
            if event == WM_CONTEXTMENU || event == NIN_SELECT || event == NIN_KEYSELECT {
                let x = (wparam & 0xffff) as u16 as i16 as i32;
                let y = ((wparam >> 16) & 0xffff) as u16 as i16 as i32;
                show_menu(hwnd, x, y);
            }
            0
        }
        WM_DISPLAY => {
            let next = PENDING.lock().ok().and_then(|mut p| p.take());
            if let Some(d) = next {
                with_app(|app| {
                    app.display = d;
                    apply(app);
                });
            }
            0
        }
        windows_sys::Win32::UI::WindowsAndMessaging::WM_TIMER if wparam == UPDATE_TIMER => {
            if with_app(|app| hand_over_if_updated(app)).unwrap_or(false) {
                DestroyWindow(hwnd);
            }
            0
        }
        WM_DESTROY => {
            with_app(|app| {
                let nid = notify_data(app.hwnd);
                Shell_NotifyIconW(NIM_DELETE, &nid);
                if let Some((_, _, h)) = app.icon.take() {
                    DestroyIcon(h);
                }
            });
            PostQuitMessage(0);
            0
        }
        _ => {
            // Explorer restarted: put the icon back.
            if with_app(|app| app.taskbar_created == msg).unwrap_or(false) {
                with_app(|app| {
                    app.added = false;
                    apply(app);
                });
                return 0;
            }
            DefWindowProcW(hwnd, msg, wparam, lparam)
        }
    }
}

/// Create the hidden window and the icon. Returns the window (as isize, so threads can post to it).
pub fn create(exe: &Path, dir: &Path) -> Option<isize> {
    // SAFETY: standard window setup.
    unsafe {
        SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        let class = wide("ClaudeApiCostTray");
        let hinst = GetModuleHandleW(null());
        let wc = WNDCLASSW { lpfnWndProc: Some(wndproc), hInstance: hinst, lpszClassName: class.as_ptr(), ..zeroed() };
        if RegisterClassW(&wc) == 0 {
            return None;
        }
        let title = wide("Claude API Cost");
        let hwnd = CreateWindowExW(0, class.as_ptr(), title.as_ptr(), WS_OVERLAPPED, 0, 0, 0, 0, null_mut(), null_mut(),
                                   hinst, null());
        if hwnd.is_null() {
            return None;
        }
        let taskbar_created = RegisterWindowMessageW(wide("TaskbarCreated").as_ptr());
        APP.with(|a| {
            *a.borrow_mut() = Some(App { hwnd, dir: dir.to_path_buf(), exe: exe.to_path_buf(), exe_id: file_id(exe),
                                         display: Display::waiting("Starting…"), icon: None, tip: String::new(),
                                         taskbar_created, added: false });
        });
        with_app(apply);
        windows_sys::Win32::UI::WindowsAndMessaging::SetTimer(hwnd, UPDATE_TIMER, UPDATE_EVERY_MS, None);
        Some(hwnd as isize)
    }
}

pub fn run_loop() -> i32 {
    // SAFETY: standard message loop.
    unsafe {
        let mut msg: MSG = zeroed();
        while GetMessageW(&mut msg, null_mut(), 0, 0) > 0 {
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }
    0
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::Band;

    /// Writes previews of the icon (on light and dark taskbars, at several sizes) and the menu dots
    /// to target/icon-preview.bmp, for looking at. Run with: cargo test -- --ignored preview
    #[test]
    #[ignore]
    fn preview() {
        let specs = [
            Icon { text: "17".into(), fill: Band::Good.fill(), ink: Band::Good.ink(), meter: Some((0.51, Band::Warning.fill())) },
            Icon { text: "63".into(), fill: Band::Warning.fill(), ink: Band::Warning.ink(), meter: Some((0.2, Band::Good.fill())) },
            Icon { text: "82".into(), fill: Band::Serious.fill(), ink: Band::Serious.ink(), meter: Some((0.95, Band::Critical.fill())) },
            Icon { text: "!".into(), fill: Band::Critical.fill(), ink: Band::Critical.ink(), meter: None },
            Icon { text: "–".into(), fill: crate::model::NEUTRAL_FILL, ink: crate::model::NEUTRAL_INK, meter: None },
        ];
        let sizes = [16, 20, 24, 28, 32, 48];
        let cell = 56;
        let (w, h) = (cell * specs.len() as i32 * 2, cell * (sizes.len() as i32 + 1));
        let mut img = vec![0u32; (w * h) as usize];
        for (half, bg) in [(0, 0xf3f3f3u32), (1, 0x202020u32)] {
            for y in 0..h {
                for x in half * w / 2..(half + 1) * w / 2 {
                    img[(y * w + x) as usize] = bg;
                }
            }
        }
        let blend = |img: &mut Vec<u32>, x: i32, y: i32, p: u32, premultiplied: bool| {
            let a = (p >> 24) as f32 / 255.0;
            let dst = img[(y * w + x) as usize];
            let ch = |s: u32, shift: u32| {
                let sc = ((p >> shift) & 0xff) as f32;
                let dc = ((dst >> shift) & 0xff) as f32;
                let v = if premultiplied { sc + dc * (1.0 - a) } else { sc * a + dc * (1.0 - a) };
                (v.round().clamp(0.0, 255.0) as u32) << s
            };
            img[(y * w + x) as usize] = ch(16, 16) | ch(8, 8) | ch(0, 0);
        };
        for half in 0..2 {
            for (i, spec) in specs.iter().enumerate() {
                for (j, &size) in sizes.iter().enumerate() {
                    let l = raster::layout(size, spec.meter.is_some());
                    // SAFETY: GDI drawing into our own bitmap.
                    let mask = unsafe { text_mask(&spec.text, &l) };
                    let px = raster::icon_pixels(spec, &l, &mask);
                    let (ox, oy) = (half * w / 2 + i as i32 * cell + 4, j as i32 * cell + 4);
                    for y in 0..l.size {
                        for x in 0..l.size {
                            blend(&mut img, ox + x, oy + y, px[(y * l.size + x) as usize], false);
                        }
                    }
                }
                if let Some(b) = [Band::Good, Band::Warning, Band::Serious, Band::Critical].get(i) {
                    let d = raster::dot_pixels(b.fill(), 16);
                    let (ox, oy) = (half * w / 2 + i as i32 * cell + 4, sizes.len() as i32 * cell + 4);
                    for y in 0..16 {
                        for x in 0..16 {
                            blend(&mut img, ox + x, oy + y, d[(y * 16 + x) as usize], true);
                        }
                    }
                }
            }
        }
        // 32-bit top-down BMP
        let mut bmp = Vec::new();
        let data = (w * h * 4) as u32;
        bmp.extend_from_slice(b"BM");
        bmp.extend_from_slice(&(54 + data).to_le_bytes());
        bmp.extend_from_slice(&[0; 4]);
        bmp.extend_from_slice(&54u32.to_le_bytes());
        bmp.extend_from_slice(&40u32.to_le_bytes());
        bmp.extend_from_slice(&w.to_le_bytes());
        bmp.extend_from_slice(&(-h).to_le_bytes());
        bmp.extend_from_slice(&1u16.to_le_bytes());
        bmp.extend_from_slice(&32u16.to_le_bytes());
        bmp.extend_from_slice(&[0; 24]);
        for p in img {
            bmp.extend_from_slice(&(p | 0xff00_0000).to_le_bytes());
        }
        std::fs::write(concat!(env!("CARGO_MANIFEST_DIR"), "/target/icon-preview.bmp"), bmp).unwrap();
    }
}
