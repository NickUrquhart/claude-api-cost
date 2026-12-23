//! The notification-area icon and its menu, in the helper. It shows the display text the reader
//! sends (already checked by frame::decode) and shows the report window. It reads no data files.

use std::cell::RefCell;
use std::mem::{size_of, zeroed};
use std::path::{Path, PathBuf};
use std::ptr::{null, null_mut};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::{Mutex, PoisonError};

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
    Shell_NotifyIconW, NIF_ICON, NIF_MESSAGE, NIF_SHOWTIP, NIF_TIP, NIM_ADD, NIM_DELETE, NIM_MODIFY,
    NIM_SETVERSION, NIN_SELECT, NOTIFYICONDATAW, NOTIFYICON_VERSION_4,
};
use windows_sys::Win32::UI::WindowsAndMessaging::{
    AppendMenuW, CreateIconIndirect, CreatePopupMenu, CreateWindowExW, DefWindowProcW, DestroyIcon, DestroyMenu,
    DestroyWindow, AllowSetForegroundWindow, DispatchMessageW, FindWindowW, GetWindowThreadProcessId, GetMenuItemCount, GetMessageW, InsertMenuItemW, KillTimer, LoadIconW,
    PostMessageW, PostQuitMessage, RegisterClassW, RegisterWindowMessageW, SendMessageTimeoutW, SetForegroundWindow, SMTO_ABORTIFHUNG, SetTimer, TrackPopupMenu,
    TranslateMessage, HICON, ICONINFO, IDI_APPLICATION, MENUITEMINFOW, MFS_DISABLED, MFS_ENABLED, MFT_STRING,
    MF_SEPARATOR, MF_STRING, MIIM_BITMAP, MIIM_FTYPE, MIIM_ID, MIIM_STATE, MIIM_STRING, MSG, SM_CXMENUCHECK,
    SM_CXSMICON, TPM_NONOTIFY, TPM_RETURNCMD, TPM_RIGHTBUTTON, WM_APP, WM_CONTEXTMENU, WM_DESTROY,
    WM_DISPLAYCHANGE, WM_DPICHANGED, WM_NULL, WM_SETTINGCHANGE, WM_TIMER, WNDCLASSW, WS_OVERLAPPED,
};

use super::util::{copy_wide, wide};
use super::window;
use crate::frame::Display;
use crate::model::Icon;
use crate::model::STALE;
use crate::raster;
use crate::report::Report;

/// How the messages begin that say the figures are old or not coming (model::menu, launcher::supervise).
const OLD: [&str; 3] = [STALE, "Not updating", "Can't start"];
const WM_TRAY: u32 = WM_APP + 1;
const WM_DISPLAY: u32 = WM_APP + 2;
const NIN_KEYSELECT: u32 = NIN_SELECT | 1;
const ID_OPEN: u32 = 1;
const ID_QUIT: u32 = 2;
const ID_INFO: u32 = 100;
const ICON_ID: u32 = 1;
/// Posted to the window (wParam 1: re-send the icon even if nothing changed) to bring the icon
/// up to date. Used instead of acting at once wherever the window procedure might have been
/// re-entered while the App is borrowed (Shell_NotifyIconW can pump messages).
const WM_REFRESH: u32 = WM_APP + 3;
/// Sent by `claude-api-cost-tray.exe --report`: show the report window.
const WM_REPORT: u32 = WM_APP + 4;
/// The answer to it. (A window that doesn't know the message answers 0.)
const SHOWN: LRESULT = 1;
const CLASS: &str = "ClaudeApiCostTray";
const UPDATE_TIMER: usize = 2;
/// One-shot: look again shortly (after a failure, or once a scale or Explorer change has settled).
const REFRESH_TIMER: usize = 3;
/// Every minute: notice an updated build, and re-assert the icon (re-add it if Explorer lost it).
const UPDATE_EVERY_MS: u32 = 60_000;
const RETRY_MS: u32 = 2_000;
const SETTLE_MS: u32 = 1_500;

/// The registered "TaskbarCreated" message, kept outside the App so that it can be recognised
/// even when the App is borrowed.
static TASKBAR_CREATED: AtomicU32 = AtomicU32::new(0);

struct App {
    hwnd: HWND,
    dir: PathBuf,
    /// This program as started, and the file it was started from.
    exe: PathBuf,
    exe_id: Option<(u32, u64)>,
    display: Display,
    icon: Option<(Icon, i32, HICON)>,
    tip: String,
    added: bool,
    /// Whether Windows accepted the current message format for the icon; clicks do nothing without it.
    versioned: bool,
}

thread_local! {
    static APP: RefCell<Option<App>> = const { RefCell::new(None) };
}

/// The latest display from the reader thread, picked up by the window on WM_DISPLAY.
static PENDING: Mutex<Option<Display>> = Mutex::new(None);

/// The latest report from the reader thread, picked up the same way.
static PENDING_REPORT: Mutex<Option<Report>> = Mutex::new(None);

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
    let mut cmd = wide(format!("\"{}\"{}", app.exe.display(), if window::is_open() { " --take-over" } else { "" }));
    let cwd = wide(&app.dir);
    // SAFETY: starts the new build. Our mutex is kept until that has worked, so a failed start
    // leaves this tray running and still guarding the sign-in; the new build waits a few seconds
    // for the mutex (launcher::take_single_instance) while this one exits.
    unsafe {
        let mut si: STARTUPINFOW = zeroed();
        si.cb = size_of::<STARTUPINFOW>() as u32;
        let mut pi: PROCESS_INFORMATION = zeroed();
        if CreateProcessW(exe.as_ptr(), cmd.as_mut_ptr(), null(), null(), 0, 0, null(), cwd.as_ptr(), &si, &mut pi) == 0 {
            return false;
        }
        windows_sys::Win32::Foundation::CloseHandle(pi.hThread);
        windows_sys::Win32::Foundation::CloseHandle(pi.hProcess);
        let m = SINGLE.swap(0, std::sync::atomic::Ordering::SeqCst);
        if m != 0 {
            windows_sys::Win32::Foundation::CloseHandle(m as _);
        }
    }
    true
}

/// From any thread: show this next.
pub fn post(hwnd: isize, d: Display) {
    // A panic caught elsewhere can poison the lock; the slot is a plain Option, so it is still sound.
    *PENDING.lock().unwrap_or_else(PoisonError::into_inner) = Some(d);
    // SAFETY: posting to our own window; harmless if it has gone.
    unsafe { PostMessageW(hwnd as HWND, WM_DISPLAY, 0, 0) };
}

/// From any thread: the report window shows this next.
pub fn post_report(hwnd: isize, r: Report) {
    *PENDING_REPORT.lock().unwrap_or_else(PoisonError::into_inner) = Some(r);
    // SAFETY: as in `post`.
    unsafe { PostMessageW(hwnd as HWND, WM_DISPLAY, 0, 0) };
}

/// Ask the tray that is running to show its report window: None if there is none, and Some(false) if it
/// doesn't answer (a version from before it had one, about to be replaced, or one that is stuck).
pub fn ask_running_tray_for_report() -> Option<bool> {
    // SAFETY: finds our own window class and sends it a message that carries nothing. The tray may come to the
    // front only if the program the user is in (this one) allows it.
    unsafe {
        let hwnd = FindWindowW(wide(CLASS).as_ptr(), null());
        if hwnd.is_null() {
            return None;
        }
        let mut pid = 0;
        GetWindowThreadProcessId(hwnd, &mut pid);
        AllowSetForegroundWindow(pid);
        let mut answer = 0;
        let sent = SendMessageTimeoutW(hwnd, WM_REPORT, 0, 0, SMTO_ABORTIFHUNG, 3000, &mut answer);
        Some(sent != 0 && answer == SHOWN as usize)
    }
}

/// Pass a new report, and any warning that the figures are old, to the report window.
fn update_report() {
    if let Some(r) = PENDING_REPORT.lock().unwrap_or_else(PoisonError::into_inner).take() {
        window::set_report(r);
    }
    let note = with_app(|app| app.display.lines.iter().map(|l| &l.text).find(|t| OLD.iter().any(|o| t.starts_with(o))).cloned());
    if let Some(note) = note {
        window::set_stale(note);
    }
}

// ------------------------------------------------------------------ drawing

/// The size the taskbar shows the icon at: its own scale, which can differ from the one Windows
/// started with (scale changed since signing in), so Windows needn't stretch the icon and blur it.
fn icon_size() -> i32 {
    // SAFETY: simple metric query.
    unsafe { GetSystemMetricsForDpi(SM_CXSMICON, taskbar_dpi()) }.clamp(16, 64)
}

/// The scale (dots per inch) of the taskbar, which can differ from the system's (another
/// monitor, or a scale changed since signing in); the system's if the taskbar can't be asked.
fn taskbar_dpi() -> u32 {
    // SAFETY: simple window queries.
    unsafe {
        let taskbar = FindWindowW(wide("Shell_TrayWnd").as_ptr(), null());
        let dpi = if taskbar.is_null() { 0 } else { GetDpiForWindow(taskbar) };
        if dpi == 0 { GetDpiForSystem() } else { dpi }
    }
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

/// The icon, or null if Windows could not make it (the caller keeps what it had and tries again).
unsafe fn make_icon(spec: &Icon, size: i32) -> HICON {
    let l = raster::layout(size, spec.meter.is_some());
    let mask = text_mask(&spec.text, &l);
    let colour = bitmap_from(&raster::icon_pixels(spec, &l, &mask), l.size);
    if colour.is_null() {
        return null_mut();
    }
    let zeros = vec![0u8; ((l.size + 15) / 16 * 2 * l.size) as usize];
    let and_mask = CreateBitmap(l.size, l.size, 1, 1, zeros.as_ptr().cast());
    if and_mask.is_null() {
        DeleteObject(colour);
        return null_mut();
    }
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

/// Bring the notification-area icon up to date with the display and the taskbar's scale. `force`
/// sends it again even if nothing changed (re-asserting it: after Explorer restarts the icon is
/// gone though Windows never said so). Returns false if something failed and should be retried.
fn apply(app: &mut App, force: bool) -> bool {
    let spec = app.display.icon();
    let size = icon_size();
    let tip = app.display.tooltip();
    let icon_changed = !matches!(&app.icon, Some((s, z, _)) if *s == spec && *z == size);
    if !icon_changed && tip == app.tip && app.added && app.versioned && !force {
        return true;
    }
    let mut nid = notify_data(app.hwnd);
    nid.uFlags = NIF_ICON | NIF_TIP | NIF_SHOWTIP | NIF_MESSAGE;
    nid.uCallbackMessage = WM_TRAY;
    let mut ok = true;
    // SAFETY: icon handles are owned here and destroyed once replaced.
    unsafe {
        let old = if icon_changed {
            let h = make_icon(&spec, size);
            if h.is_null() {
                // Keep showing the icon we have, and don't record this one as shown: the next
                // pass (soon, see `refresh`) tries again.
                ok = false;
                None
            } else {
                app.icon.replace((spec, size, h)).map(|(_, _, h)| h)
            }
        } else {
            None
        };
        // With no icon of ours yet (the first one failed), a stock one holds the place. It is
        // shared, never destroyed.
        nid.hIcon = match &app.icon {
            Some((_, _, h)) => *h,
            None => LoadIconW(null_mut(), IDI_APPLICATION),
        };
        copy_wide(&mut nid.szTip, &tip);
        // Modify first: it succeeds whenever the icon is there, and fails when it is not (never
        // added, or Explorer restarted); only then add it. Adding an icon that exists would fail.
        app.added = Shell_NotifyIconW(NIM_MODIFY, &nid) != 0;
        if !app.added {
            app.versioned = false;
            app.added = Shell_NotifyIconW(NIM_ADD, &nid) != 0;
        }
        // Apart from adding: a busy Explorer can report a failed add for an icon it did add, and the
        // next pass then finds it already there.
        if app.added && !app.versioned {
            nid.Anonymous.uVersion = NOTIFYICON_VERSION_4;
            app.versioned = Shell_NotifyIconW(NIM_SETVERSION, &nid) != 0;
        }
        if let Some(h) = old {
            DestroyIcon(h);
        }
    }
    app.tip = tip;
    ok && app.added && app.versioned
}

/// Run `apply` now if the App is free; if not (the window procedure was re-entered from inside
/// a Shell call), or if it fails, look again shortly. Never loses an update: the display waits
/// in PENDING until `apply_pending` takes it.
fn refresh(hwnd: HWND, force: bool) {
    let done = with_app(|app| {
        apply_pending(app);
        apply(app, force)
    });
    if done != Some(true) {
        schedule(hwnd, RETRY_MS);
    }
}

/// Take the newest display from the reader thread, if there is one.
fn apply_pending(app: &mut App) {
    if let Some(d) = PENDING.lock().unwrap_or_else(PoisonError::into_inner).take() {
        app.display = d;
    }
}

/// Look again in `ms` (replacing any earlier wait).
fn schedule(hwnd: HWND, ms: u32) {
    // SAFETY: a timer on our own window; harmless if the window has gone.
    unsafe { SetTimer(hwnd, REFRESH_TIMER, ms, None) };
}

/// Something about the screens or the taskbar changed (scale, monitors, Explorer): redo the icon
/// at once, and again once things have settled, as the taskbar may take a moment to follow.
fn rescale(hwnd: HWND, force: bool) {
    refresh(hwnd, force);
    schedule(hwnd, SETTLE_MS);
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
        // Explorer can be busy (just after sign-in, say). The tray keeps trying, so this does too, for a while;
        // and as in `refresh`, an add that was reported as failed may have worked.
        let (mut added, mut err, mut tries) = (false, 0, 0);
        while !added && tries < 15 {
            if tries > 0 {
                std::thread::sleep(std::time::Duration::from_secs(1));
            }
            tries += 1;
            added = Shell_NotifyIconW(NIM_ADD, &nid) != 0;
            err = GetLastError();
            added = added || Shell_NotifyIconW(NIM_MODIFY, &nid) != 0;
        }
        if added {
            Shell_NotifyIconW(NIM_DELETE, &nid);
        }
        DestroyWindow(hwnd);
        match (added, tries) {
            (true, 1) => Ok("yes".into()),
            (true, n) => Ok(format!("yes, at try {n}")),
            _ => Err(format!("Windows refused {tries} times (error {err})")),
        }
    }
}

// ------------------------------------------------------------------ the menu

fn show_menu(hwnd: HWND, x: i32, y: i32) {
    let Some(lines) = with_app(|app| app.display.lines.clone()) else { return };
    // SAFETY: metric query. At the taskbar's scale, as the menu opens from there.
    let dot = unsafe { GetSystemMetricsForDpi(SM_CXMENUCHECK, taskbar_dpi()) }.clamp(12, 64);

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
            ID_OPEN => window::show(),
            ID_QUIT => {
                DestroyWindow(hwnd);
            }
            _ => {}
        }
    }
}

// ------------------------------------------------------------------ window

/// The window procedure. With the helper built to unwind, a panic below is caught here instead
/// of crossing into Windows (which would be undefined behaviour): the message is treated as
/// unhandled and the icon carries on. (Panicking is not expected; the one known cause, a float
/// clamp in the dot geometry, is fixed in raster.rs.)
unsafe extern "system" fn wndproc(hwnd: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    match catch_unwind(AssertUnwindSafe(|| wndproc_inner(hwnd, msg, wparam, lparam))) {
        Ok(r) => r,
        Err(_) => {
            if msg == WM_DESTROY {
                PostQuitMessage(0); // never leave the message loop running with no window
            }
            DefWindowProcW(hwnd, msg, wparam, lparam)
        }
    }
}

// This is a hidden top-level window, not a message-only one (HWND_MESSAGE): message-only windows
// are not sent broadcasts, and the ones handled below (TaskbarCreated, WM_DISPLAYCHANGE,
// WM_SETTINGCHANGE) are broadcasts. WM_DPICHANGED is only sent to a window when the scale of its
// own monitor changes, so the taskbar's scale is also re-read when the others arrive and on the
// timer.
unsafe fn wndproc_inner(hwnd: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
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
        // A new display from the reader, or a request to look again (see `refresh`).
        WM_DISPLAY | WM_REFRESH => {
            refresh(hwnd, wparam != 0);
            update_report();
            0
        }
        WM_REPORT => {
            window::show();
            SHOWN
        }
        WM_TIMER if wparam == UPDATE_TIMER => {
            if with_app(|app| hand_over_if_updated(app)).unwrap_or(false) {
                DestroyWindow(hwnd);
            } else {
                // Re-assert the icon (Explorer may have lost it without telling us) and pick up
                // a changed taskbar scale.
                refresh(hwnd, true);
            }
            0
        }
        WM_TIMER if wparam == REFRESH_TIMER => {
            KillTimer(hwnd, REFRESH_TIMER); // one-shot
            refresh(hwnd, true);
            0
        }
        // The scale or the monitors changed: draw the icon at the taskbar's new size now, not
        // when the next frame arrives.
        WM_DPICHANGED | WM_DISPLAYCHANGE | WM_SETTINGCHANGE => {
            rescale(hwnd, false);
            DefWindowProcW(hwnd, msg, wparam, lparam)
        }
        WM_DESTROY => {
            // Remove the icon even if the App is busy (the Shell call needs only the window).
            Shell_NotifyIconW(NIM_DELETE, &notify_data(hwnd));
            KillTimer(hwnd, REFRESH_TIMER);
            KillTimer(hwnd, UPDATE_TIMER);
            with_app(|app| {
                if let Some((_, _, h)) = app.icon.take() {
                    DestroyIcon(h);
                }
            });
            PostQuitMessage(0);
            0
        }
        _ => {
            // Explorer restarted: its icons are gone, so put ours back. Done from the message
            // loop (posted), not here, as this may be inside a Shell call with the App borrowed.
            let created = TASKBAR_CREATED.load(Ordering::Relaxed);
            if created != 0 && msg == created {
                PostMessageW(hwnd, WM_REFRESH, 1, 0);
                schedule(hwnd, SETTLE_MS); // and again once the new taskbar is ready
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
        let class = wide(CLASS);
        let hinst = GetModuleHandleW(null());
        let wc = WNDCLASSW { lpfnWndProc: Some(wndproc), hInstance: hinst, lpszClassName: class.as_ptr(), ..zeroed() };
        if RegisterClassW(&wc) == 0 {
            return None;
        }
        let title = wide("Claude API Cost");
        TASKBAR_CREATED.store(RegisterWindowMessageW(wide("TaskbarCreated").as_ptr()), Ordering::Relaxed);
        let hwnd = CreateWindowExW(0, class.as_ptr(), title.as_ptr(), WS_OVERLAPPED, 0, 0, 0, 0, null_mut(), null_mut(),
                                   hinst, null());
        if hwnd.is_null() {
            return None;
        }
        APP.with(|a| {
            *a.borrow_mut() = Some(App { hwnd, dir: dir.to_path_buf(), exe: exe.to_path_buf(), exe_id: file_id(exe),
                                         display: Display::waiting("Starting…"), icon: None, tip: String::new(),
                                         added: false, versioned: false });
        });
        refresh(hwnd, false);
        SetTimer(hwnd, UPDATE_TIMER, UPDATE_EVERY_MS, None);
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
