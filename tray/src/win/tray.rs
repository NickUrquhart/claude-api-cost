//! The notification-area icon and its menu. Runs inside the sandbox.

use std::cell::RefCell;
use std::mem::{size_of, zeroed};
use std::path::{Path, PathBuf};
use std::ptr::{null, null_mut};

use windows_sys::Win32::Foundation::{GetLastError, ERROR_ALREADY_EXISTS, HANDLE, HWND, LPARAM, LRESULT, TRUE, WPARAM};
use windows_sys::Win32::Graphics::Gdi::{
    CreateCompatibleDC, CreateDIBSection, CreateFontW, DeleteDC, DeleteObject, DrawTextW, GdiFlush, SelectObject,
    SetBkMode, SetTextColor, ANTIALIASED_QUALITY, BITMAPINFO, BITMAPINFOHEADER, BI_RGB, CLIP_DEFAULT_PRECIS,
    DEFAULT_CHARSET, DEFAULT_PITCH, DIB_RGB_COLORS, DT_CENTER, DT_NOPREFIX, DT_SINGLELINE, DT_VCENTER, FW_BOLD,
    HBITMAP, OUT_DEFAULT_PRECIS, TRANSPARENT,
};
use windows_sys::Win32::Foundation::RECT;
use windows_sys::Win32::Storage::FileSystem::WriteFile;
use windows_sys::Win32::System::LibraryLoader::GetModuleHandleW;
use windows_sys::Win32::System::Threading::CreateMutexW;
use windows_sys::Win32::UI::HiDpi::{
    GetDpiForSystem, GetSystemMetricsForDpi, SetProcessDpiAwarenessContext, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
};
use windows_sys::Win32::UI::Shell::{
    Shell_NotifyIconW, NIF_ICON, NIF_MESSAGE, NIF_SHOWTIP, NIF_TIP, NIM_ADD, NIM_DELETE, NIM_MODIFY, NIM_SETVERSION,
    NIN_SELECT, NOTIFYICONDATAW, NOTIFYICON_VERSION_4,
};
use windows_sys::Win32::UI::WindowsAndMessaging::{
    AllowSetForegroundWindow, AppendMenuW, CreateIconIndirect, CreatePopupMenu, CreateWindowExW, DefWindowProcW,
    DestroyIcon, DestroyMenu, DestroyWindow, DispatchMessageW, GetMenuItemCount, GetMessageW, InsertMenuItemW,
    LoadIconW, PostMessageW, PostQuitMessage, RegisterClassW, RegisterWindowMessageW, SetForegroundWindow, SetTimer,
    TrackPopupMenu, TranslateMessage, HICON, ICONINFO, IDI_APPLICATION, MENUITEMINFOW, MFS_DISABLED, MFS_ENABLED,
    MFT_STRING, MF_SEPARATOR, MF_STRING, MIIM_BITMAP, MIIM_FTYPE, MIIM_ID, MIIM_STATE, MIIM_STRING, MSG, SM_CXMENUCHECK,
    SM_CXSMICON, TPM_NONOTIFY, TPM_RETURNCMD, TPM_RIGHTBUTTON, WM_APP, WM_CONTEXTMENU, WM_DESTROY, WM_NULL, WM_TIMER,
    WNDCLASSW, WS_OVERLAPPED,
};

use super::util::{copy_wide, local, now, read_json, wide};
use crate::model::{self, Icon, State};
use crate::raster;

const WM_TRAY: u32 = WM_APP + 1;
const NIN_KEYSELECT: u32 = NIN_SELECT | 1;
const TIMER_ID: usize = 1;
const REFRESH_MS: u32 = 15_000;
const ID_OPEN: u32 = 1;
const ID_QUIT: u32 = 2;
const ID_INFO: u32 = 100;
const ICON_ID: u32 = 1;

struct App {
    hwnd: HWND,
    dir: PathBuf,
    pipe: HANDLE,
    parent: u32,
    state: State,
    icon: Option<(Icon, i32, HICON)>,
    tip: String,
    taskbar_created: u32,
    added: bool,
}

thread_local! {
    static APP: RefCell<Option<App>> = const { RefCell::new(None) };
}

fn with_app<R>(f: impl FnOnce(&mut App) -> R) -> Option<R> {
    APP.with(|a| a.try_borrow_mut().ok().and_then(|mut a| a.as_mut().map(f)))
}

// ------------------------------------------------------------------ drawing

fn icon_size() -> i32 {
    // SAFETY: simple metric queries.
    unsafe { GetSystemMetricsForDpi(SM_CXSMICON, GetDpiForSystem()) }.clamp(16, 64)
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

/// The number's coverage mask, drawn by Windows in its UI font.
unsafe fn text_mask(text: &str, l: &raster::Layout) -> Vec<u8> {
    let s = l.size;
    let mut mask = vec![0u8; (s * s) as usize];
    let Some((bmp, bits)) = dib(s) else { return mask };
    let dc = CreateCompatibleDC(null_mut());
    let old_bmp = SelectObject(dc, bmp);
    let face = wide("Segoe UI");
    let font = CreateFontW(-raster::font_px(l, text.chars().count()), 0, 0, 0, FW_BOLD as i32, 0, 0, 0,
                           u32::from(DEFAULT_CHARSET), u32::from(OUT_DEFAULT_PRECIS), u32::from(CLIP_DEFAULT_PRECIS),
                           u32::from(ANTIALIASED_QUALITY), u32::from(DEFAULT_PITCH), face.as_ptr());
    let old_font = SelectObject(dc, font);
    SetBkMode(dc, TRANSPARENT as _);
    SetTextColor(dc, 0x00ff_ffff);
    let mut rect = RECT { left: 0, top: 0, right: s, bottom: l.square };
    let w: Vec<u16> = text.encode_utf16().collect();
    DrawTextW(dc, w.as_ptr(), w.len() as i32, &mut rect, DT_CENTER | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX);
    GdiFlush();
    let px = std::slice::from_raw_parts(bits, (s * s) as usize);
    for (m, p) in mask.iter_mut().zip(px) {
        *m = ((p >> 16) & 0xff).max(p & 0xff) as u8;
    }
    SelectObject(dc, old_font);
    SelectObject(dc, old_bmp);
    DeleteObject(font);
    DeleteDC(dc);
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
    let and_mask = windows_sys::Win32::Graphics::Gdi::CreateBitmap(l.size, l.size, 1, 1, zeros.as_ptr().cast());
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

fn refresh(app: &mut App) {
    let now_t = now();
    let limits = read_json(&app.dir.join("limits.json"));
    let summary = read_json(&app.dir.join("summary.json"));
    app.state = model::state(limits.as_ref(), summary.as_ref(), now_t);
    let spec = model::icon(&app.state);
    let size = icon_size();
    let tip = model::tooltip(&app.state, local(now_t), &local);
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

fn escape(text: &str) -> String {
    text.replace('&', "&&") // menus treat & as a keyboard-shortcut marker
}

/// The sandbox can't start a browser, so the helper outside it opens the report.
fn ask_to_open_report(pipe: HANDLE, parent: u32) {
    // SAFETY: lets the helper bring the browser to the front, then sends one byte on our pipe.
    unsafe {
        if parent != 0 {
            AllowSetForegroundWindow(parent);
        }
        let mut n = 0u32;
        WriteFile(pipe, b"R".as_ptr(), 1, &mut n, null_mut());
    }
}

fn show_menu(hwnd: HWND, x: i32, y: i32) {
    let Some((lines, dot_size, pipe, parent)) = with_app(|app| {
        refresh(app);
        let n = now();
        // SAFETY: metric query.
        let dot = unsafe { GetSystemMetricsForDpi(SM_CXMENUCHECK, GetDpiForSystem()) }.clamp(12, 64);
        (model::menu(&app.state, local(n), &local), dot, app.pipe, app.parent)
    }) else { return };

    // SAFETY: a popup menu and its bitmaps, all destroyed before returning.
    unsafe {
        let menu = CreatePopupMenu();
        let mut bitmaps = Vec::new();
        let mut texts = Vec::new();
        for (i, line) in lines.iter().enumerate() {
            if line.separator_before {
                AppendMenuW(menu, MF_SEPARATOR, 0, null());
            }
            texts.push(wide(escape(&line.text)));
            let mut mii: MENUITEMINFOW = zeroed();
            mii.cbSize = size_of::<MENUITEMINFOW>() as u32;
            mii.fMask = MIIM_STRING | MIIM_ID | MIIM_STATE | MIIM_FTYPE;
            mii.fType = MFT_STRING;
            mii.fState = if line.primary { MFS_ENABLED } else { MFS_DISABLED };
            mii.wID = ID_INFO + i as u32;
            mii.dwTypeData = texts.last_mut().unwrap().as_mut_ptr();
            if let Some(band) = line.band {
                let bmp = bitmap_from(&raster::dot_pixels(band.fill(), dot_size), dot_size.clamp(8, 128));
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
            ID_OPEN => ask_to_open_report(pipe, parent),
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
        WM_TIMER => {
            with_app(refresh);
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
                    refresh(app);
                });
                return 0;
            }
            DefWindowProcW(hwnd, msg, wparam, lparam)
        }
    }
}

pub fn run(dir: &Path, pipe: HANDLE, parent: u32) -> i32 {
    // SAFETY: standard window and message loop setup.
    unsafe {
        SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        let single = wide("claude-api-cost-tray");
        CreateMutexW(null(), TRUE, single.as_ptr());
        if GetLastError() == ERROR_ALREADY_EXISTS {
            return 0;
        }
        let class = wide("ClaudeApiCostTray");
        let hinst = GetModuleHandleW(null());
        let wc = WNDCLASSW { lpfnWndProc: Some(wndproc), hInstance: hinst, lpszClassName: class.as_ptr(), ..zeroed() };
        if RegisterClassW(&wc) == 0 {
            return 1;
        }
        let title = wide("Claude API Cost");
        let hwnd = CreateWindowExW(0, class.as_ptr(), title.as_ptr(), WS_OVERLAPPED, 0, 0, 0, 0, null_mut(), null_mut(),
                                   hinst, null());
        if hwnd.is_null() {
            return 1;
        }
        let taskbar_created = RegisterWindowMessageW(wide("TaskbarCreated").as_ptr());
        APP.with(|a| {
            *a.borrow_mut() = Some(App { hwnd, dir: dir.to_path_buf(), pipe, parent, state: State::default(), icon: None,
                                         tip: String::new(), taskbar_created, added: false });
        });
        with_app(refresh);
        SetTimer(hwnd, TIMER_ID, REFRESH_MS, None);
        let mut msg: MSG = zeroed();
        while GetMessageW(&mut msg, null_mut(), 0, 0) > 0 {
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
        0
    }
}
