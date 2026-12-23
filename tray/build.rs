//! Gives the Windows programs a name, version and icon (Task Manager, Settings and Explorer show them),
//! by writing a compiled resource file for the linker. Plain Rust, no tools or crates: the format is
//! Microsoft's RESOURCEHEADER, VS_VERSIONINFO and GRPICONDIR, and the same source gives the same bytes.

use std::env::var;

const BRITISH_ENGLISH: u16 = 0x0809;
const UNICODE: u16 = 1200;

fn wide(s: &str) -> Vec<u8> {
    s.encode_utf16().chain([0]).flat_map(u16::to_le_bytes).collect()
}

fn pad(v: &mut Vec<u8>) {
    v.resize(v.len().next_multiple_of(4), 0);
}

/// One resource: its header, then its data.
fn resource(out: &mut Vec<u8>, kind: u16, id: u16, data: &[u8]) {
    out.extend((data.len() as u32).to_le_bytes());
    out.extend(32u32.to_le_bytes());
    for v in [0xffff, kind, 0xffff, id, 0, 0, 0x1030, BRITISH_ENGLISH, 0, 0, 0, 0] {
        out.extend(u16::to_le_bytes(v));
    }
    out.extend(data);
    pad(out);
}

/// A VS_VERSIONINFO node: `count` is the value's length in the unit its type uses.
fn node(key: &str, text: bool, value: &[u8], count: usize, children: &[Vec<u8>]) -> Vec<u8> {
    let mut v = vec![0, 0];
    v.extend((count as u16).to_le_bytes());
    v.extend(u16::from(text).to_le_bytes());
    v.extend(wide(key));
    pad(&mut v);
    v.extend(value);
    for c in children {
        pad(&mut v);
        v.extend(c);
    }
    let len = v.len() as u16;
    v[..2].copy_from_slice(&len.to_le_bytes());
    v
}

fn version_info(file: &str, description: &str) -> Vec<u8> {
    let part = |n: &str| var(format!("CARGO_PKG_VERSION_{n}")).unwrap().parse::<u32>().unwrap();
    let (high, low) = (part("MAJOR") << 16 | part("MINOR"), part("PATCH") << 16);
    // VS_FIXEDFILEINFO: signature, structure version, file and product version, flags, Windows, application.
    let fixed: Vec<u8> = [0xfeef_04bd, 0x1_0000, high, low, high, low, 0x3f, 0, 0x4_0004, 1, 0, 0, 0].iter().flat_map(|v: &u32| v.to_le_bytes()).collect();
    let version = var("CARGO_PKG_VERSION").unwrap();
    let file_name = format!("{file}.exe");
    let strings: Vec<Vec<u8>> = [("CompanyName", "claude-api-cost"), ("FileDescription", description), ("FileVersion", &version),
                                 ("InternalName", file), ("LegalCopyright", "MIT licence"), ("OriginalFilename", &file_name),
                                 ("ProductName", "Claude API Cost"), ("ProductVersion", &version)]
        .iter().map(|(k, v)| node(k, true, &wide(v), v.encode_utf16().count() + 1, &[])).collect();
    let table = node(&format!("{BRITISH_ENGLISH:04x}{UNICODE:04x}"), true, &[], 0, &strings);
    let translation: Vec<u8> = [BRITISH_ENGLISH, UNICODE].iter().flat_map(|v| v.to_le_bytes()).collect();
    node("VS_VERSION_INFO", false, &fixed, fixed.len(), &[
        node("StringFileInfo", true, &[], 0, &[table]),
        node("VarFileInfo", true, &[], 0, &[node("Translation", false, &translation, 4, &[])]),
    ])
}

/// Whether a point (0-1 across, 0-1 down) is in a box with rounded corners.
fn inside((x, y): (f32, f32), (x0, y0, x1, y1): (f32, f32, f32, f32), r: f32) -> bool {
    let (cx, cy) = (x.clamp(x0 + r, x1 - r), y.clamp(y0 + r, y1 - r));
    (x - cx).powi(2) + (y - cy).powi(2) <= r * r
}

/// The icon at one size: three rising white bars on a blue tile, as a bitmap with an (empty) mask.
fn icon(size: u32) -> Vec<u8> {
    let mut v: Vec<u8> = [40, size, size * 2, 1 | 32 << 16, 0, 0, 0, 0, 0, 0].iter().flat_map(|n: &u32| n.to_le_bytes()).collect();
    for row in (0..size).rev() {
        for col in 0..size {
            let (mut tile, mut bar) = (0u32, 0u32);
            for s in 0..64 {
                let at = |p: u32, s: u32| (p as f32 + (s as f32 + 0.5) / 8.0) / size as f32;
                let p = (at(col, s % 8), at(row, s / 8));
                tile += u32::from(inside(p, (0.02, 0.02, 0.98, 0.98), 0.2));
                bar += u32::from([(0.2, 0.55), (0.42, 0.38), (0.64, 0.2)].iter().any(|(x, top)| inside(p, (*x, *top, x + 0.16, 0.8), 0.03)));
            }
            let mix = |c: u32| ((c * (tile - bar) + 255 * bar) / tile.max(1)) as u8;
            v.extend([mix(0xc9), mix(0x63), mix(0x25), (tile * 255 / 64) as u8]);
        }
    }
    v.resize(v.len() + (size.div_ceil(32) * 4 * size) as usize, 0);
    v
}

fn main() {
    println!("cargo::rerun-if-changed=build.rs");
    if var("CARGO_CFG_TARGET_OS").as_deref() != Ok("windows") || var("CARGO_CFG_TARGET_ENV").as_deref() != Ok("msvc") {
        return;
    }
    let sizes = [16u32, 20, 24, 32, 48, 64];
    let mut group: Vec<u8> = [0, 1, sizes.len() as u16].iter().flat_map(|v| v.to_le_bytes()).collect();
    let mut icons = Vec::new();
    for (i, size) in sizes.iter().enumerate() {
        let (id, image) = (i as u16 + 1, icon(*size));
        group.extend([*size as u8, *size as u8, 0, 0, 1, 0, 32, 0]);
        group.extend((image.len() as u32).to_le_bytes());
        group.extend(id.to_le_bytes());
        resource(&mut icons, 3, id, &image); // RT_ICON
    }
    resource(&mut icons, 14, 1, &group); // RT_GROUP_ICON
    for (file, description) in [("claude-api-cost-tray", "Claude API Cost"), ("claude-api-cost-job", "Claude API Cost background job")] {
        // An empty resource marks the file as 32-bit.
        let mut res: Vec<u8> = [0u32, 32, 0xffff, 0xffff, 0, 0, 0, 0].iter().flat_map(|v| v.to_le_bytes()).collect();
        res.extend(&icons);
        resource(&mut res, 16, 1, &version_info(file, description)); // RT_VERSION
        let path = format!("{}/{file}.res", var("OUT_DIR").unwrap());
        std::fs::write(&path, res).unwrap();
        println!("cargo::rustc-link-arg-bin={file}={path}");
    }
}
