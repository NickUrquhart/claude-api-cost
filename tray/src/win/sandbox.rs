//! The AppContainer sandbox: a profile with no capabilities (so no network), read-and-run access
//! to the data folder only. The reader runs inside it, and also inside a job object that stops it
//! starting any other program or touching the clipboard and other programs' windows, and ends
//! it when the helper ends.

use std::mem::{size_of, size_of_val, zeroed};
use std::path::Path;
use std::ptr::{null, null_mut};

use windows_sys::Win32::Foundation::{
    CloseHandle, GetLastError, LocalFree, ERROR_ALREADY_EXISTS, HANDLE, HANDLE_FLAG_INHERIT, SetHandleInformation, TRUE,
};
use windows_sys::Win32::Security::Authorization::{
    GetNamedSecurityInfoW, SetEntriesInAclW, SetNamedSecurityInfoW, EXPLICIT_ACCESS_W, GRANT_ACCESS,
    NO_MULTIPLE_TRUSTEE, SE_FILE_OBJECT, TRUSTEE_IS_SID, TRUSTEE_IS_WELL_KNOWN_GROUP, TRUSTEE_W,
};
use windows_sys::Win32::Security::Isolation::{CreateAppContainerProfile, DeriveAppContainerSidFromAppContainerName};
use windows_sys::Win32::Security::{
    EqualSid, FreeSid, GetAce, GetAclInformation, GetTokenInformation, TokenIsAppContainer, AclSizeInformation,
    ACCESS_ALLOWED_ACE, ACL, ACL_SIZE_INFORMATION, CONTAINER_INHERIT_ACE, DACL_SECURITY_INFORMATION, INHERIT_ONLY_ACE,
    OBJECT_INHERIT_ACE, PSECURITY_DESCRIPTOR, PSID, SECURITY_ATTRIBUTES, SECURITY_CAPABILITIES,
    SUB_CONTAINERS_AND_OBJECTS_INHERIT, TOKEN_QUERY,
};
use windows_sys::Win32::Storage::FileSystem::{FILE_GENERIC_EXECUTE, FILE_GENERIC_READ};
use windows_sys::Win32::System::Pipes::CreatePipe;
use windows_sys::Win32::System::SystemServices::ACCESS_ALLOWED_ACE_TYPE;
use windows_sys::Win32::System::JobObjects::{
    AssignProcessToJobObject, CreateJobObjectW, JobObjectBasicUIRestrictions, JobObjectExtendedLimitInformation,
    SetInformationJobObject, JOBOBJECT_BASIC_UI_RESTRICTIONS, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
    JOB_OBJECT_LIMIT_ACTIVE_PROCESS, JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    JOB_OBJECT_UILIMIT_DESKTOP, JOB_OBJECT_UILIMIT_DISPLAYSETTINGS, JOB_OBJECT_UILIMIT_EXITWINDOWS,
    JOB_OBJECT_UILIMIT_GLOBALATOMS, JOB_OBJECT_UILIMIT_HANDLES, JOB_OBJECT_UILIMIT_READCLIPBOARD,
    JOB_OBJECT_UILIMIT_SYSTEMPARAMETERS, JOB_OBJECT_UILIMIT_WRITECLIPBOARD,
};
use windows_sys::Win32::System::Threading::{
    CreateProcessW, DeleteProcThreadAttributeList, GetCurrentProcess, InitializeProcThreadAttributeList,
    OpenProcessToken, ResumeThread, TerminateProcess, UpdateProcThreadAttribute, CREATE_SUSPENDED,
    EXTENDED_STARTUPINFO_PRESENT,
    LPPROC_THREAD_ATTRIBUTE_LIST, PROCESS_INFORMATION, PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
    PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES, STARTUPINFOEXW,
};

use super::util::wide;

/// The sandbox's name. Windows keeps its profile under %LOCALAPPDATA%\Packages\<name>;
/// `claude-api-cost uninstall` deletes it.
pub const NAME: &str = "claude-api-cost.tray";
const ACCESS: u32 = FILE_GENERIC_READ | FILE_GENERIC_EXECUTE;

pub struct Sid(PSID);

impl Drop for Sid {
    fn drop(&mut self) {
        // SAFETY: allocated by CreateAppContainerProfile / DeriveAppContainerSidFromAppContainerName.
        unsafe { FreeSid(self.0) };
    }
}

pub fn in_app_container() -> bool {
    // SAFETY: querying our own token into a u32.
    unsafe {
        let mut token: HANDLE = null_mut();
        if OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut token) == 0 {
            return false;
        }
        let mut is_ac: u32 = 0;
        let mut len = 0u32;
        let ok = GetTokenInformation(token, TokenIsAppContainer, (&mut is_ac as *mut u32).cast(), 4, &mut len);
        CloseHandle(token);
        ok != 0 && is_ac != 0
    }
}

/// The sandbox's identity, creating its profile the first time.
pub fn profile() -> Result<Sid, String> {
    let name = wide(NAME);
    let display = wide("Claude API Cost");
    let about = wide("Notification-area icon for claude-api-cost: no network access, read-only access to its data folder");
    let mut sid: PSID = null_mut();
    // SAFETY: valid strings; the SID is freed by Sid's Drop.
    unsafe {
        let mut hr = CreateAppContainerProfile(name.as_ptr(), display.as_ptr(), about.as_ptr(), null(), 0, &mut sid);
        if hr == (0x8007_0000u32 | ERROR_ALREADY_EXISTS) as i32 {
            hr = DeriveAppContainerSidFromAppContainerName(name.as_ptr(), &mut sid);
        }
        if hr < 0 || sid.is_null() {
            return Err(format!("could not set up the sandbox (0x{:08x})", hr as u32));
        }
    }
    Ok(Sid(sid))
}

/// Whether the folder's access list already lets the sandbox read and run what's in it.
unsafe fn has_grant(dacl: *const ACL, sid: PSID) -> bool {
    if dacl.is_null() {
        return false;
    }
    let mut info: ACL_SIZE_INFORMATION = zeroed();
    if GetAclInformation(dacl, (&mut info as *mut ACL_SIZE_INFORMATION).cast(), size_of::<ACL_SIZE_INFORMATION>() as u32,
                         AclSizeInformation) == 0 {
        return false;
    }
    for i in 0..info.AceCount {
        let mut ace: *mut core::ffi::c_void = null_mut();
        if GetAce(dacl, i, &mut ace) == 0 {
            continue;
        }
        let ace = &*(ace as *const ACCESS_ALLOWED_ACE);
        let flags = u32::from(ace.Header.AceFlags);
        if u32::from(ace.Header.AceType) == ACCESS_ALLOWED_ACE_TYPE
            && ace.Mask & ACCESS == ACCESS
            && flags & (OBJECT_INHERIT_ACE | CONTAINER_INHERIT_ACE) == (OBJECT_INHERIT_ACE | CONTAINER_INHERIT_ACE)
            && flags & INHERIT_ONLY_ACE == 0
            && EqualSid((&ace.SidStart as *const u32) as PSID, sid) != 0
        {
            return true;
        }
    }
    false
}

/// Let the sandbox read (and run) the data folder and everything in it. Nothing else.
pub fn grant_read(dir: &Path, sid: &Sid) -> Result<(), String> {
    let path = wide(dir);
    // SAFETY: the descriptor and new ACL are freed with LocalFree; pointers are valid for the calls.
    unsafe {
        let mut dacl: *mut ACL = null_mut();
        let mut sd: PSECURITY_DESCRIPTOR = null_mut();
        let e = GetNamedSecurityInfoW(path.as_ptr(), SE_FILE_OBJECT, DACL_SECURITY_INFORMATION, null_mut(), null_mut(),
                                      &mut dacl, null_mut(), &mut sd);
        if e != 0 {
            return Err(format!("could not read the data folder's permissions (error {e})"));
        }
        if has_grant(dacl, sid.0) {
            LocalFree(sd);
            return Ok(());
        }
        let ea = EXPLICIT_ACCESS_W {
            grfAccessPermissions: ACCESS,
            grfAccessMode: GRANT_ACCESS,
            grfInheritance: SUB_CONTAINERS_AND_OBJECTS_INHERIT,
            Trustee: TRUSTEE_W {
                pMultipleTrustee: null_mut(),
                MultipleTrusteeOperation: NO_MULTIPLE_TRUSTEE,
                TrusteeForm: TRUSTEE_IS_SID,
                TrusteeType: TRUSTEE_IS_WELL_KNOWN_GROUP,
                ptstrName: sid.0.cast(),
            },
        };
        let mut new_acl: *mut ACL = null_mut();
        let e = SetEntriesInAclW(1, &ea, dacl, &mut new_acl);
        if e != 0 {
            LocalFree(sd);
            return Err(format!("could not build the data folder's permissions (error {e})"));
        }
        let e = SetNamedSecurityInfoW(path.as_ptr(), SE_FILE_OBJECT, DACL_SECURITY_INFORMATION, null_mut(), null_mut(),
                                      new_acl, null());
        LocalFree(new_acl.cast());
        LocalFree(sd);
        if e != 0 {
            return Err(format!("could not set the data folder's permissions (error {e})"));
        }
    }
    Ok(())
}

pub struct Child {
    pub process: HANDLE,
    /// Read end of the pipe the reader sends its updates on.
    pub pipe: HANDLE,
    /// Closing it (or this process ending) ends the reader.
    pub job: HANDLE,
}

/// A job that allows one process, no UI access beyond its own, and kills it when closed.
unsafe fn job() -> Result<HANDLE, String> {
    let job = CreateJobObjectW(null(), null());
    if job.is_null() {
        return Err(format!("could not create a job (error {})", GetLastError()));
    }
    let mut limits: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = zeroed();
    limits.BasicLimitInformation.LimitFlags =
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_ACTIVE_PROCESS | JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION;
    limits.BasicLimitInformation.ActiveProcessLimit = 1;
    let ui = JOBOBJECT_BASIC_UI_RESTRICTIONS {
        UIRestrictionsClass: JOB_OBJECT_UILIMIT_HANDLES | JOB_OBJECT_UILIMIT_READCLIPBOARD | JOB_OBJECT_UILIMIT_WRITECLIPBOARD
            | JOB_OBJECT_UILIMIT_SYSTEMPARAMETERS | JOB_OBJECT_UILIMIT_DISPLAYSETTINGS | JOB_OBJECT_UILIMIT_GLOBALATOMS
            | JOB_OBJECT_UILIMIT_DESKTOP | JOB_OBJECT_UILIMIT_EXITWINDOWS,
    };
    if SetInformationJobObject(job, JobObjectExtendedLimitInformation, (&limits as *const JOBOBJECT_EXTENDED_LIMIT_INFORMATION).cast(),
                               size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32) == 0
        || SetInformationJobObject(job, JobObjectBasicUIRestrictions, (&ui as *const JOBOBJECT_BASIC_UI_RESTRICTIONS).cast(),
                                   size_of::<JOBOBJECT_BASIC_UI_RESTRICTIONS>() as u32) == 0
    {
        let e = GetLastError();
        CloseHandle(job);
        return Err(format!("could not limit the job (error {e})"));
    }
    Ok(job)
}

/// Start the reader (this program with --sandboxed) inside the sandbox and the job. Only the
/// pipe's write end is handed to it.
pub fn spawn(exe: &Path, dir: &Path, sid: &Sid, selftest: bool) -> Result<Child, String> {
    // SAFETY: standard CreateProcess with an attribute list; every handle is closed on all paths.
    unsafe {
        let sa = SECURITY_ATTRIBUTES { nLength: size_of::<SECURITY_ATTRIBUTES>() as u32, lpSecurityDescriptor: null_mut(),
                                       bInheritHandle: TRUE };
        let (mut read, mut write): (HANDLE, HANDLE) = (null_mut(), null_mut());
        if CreatePipe(&mut read, &mut write, &sa, 0) == 0 {
            return Err(format!("could not create a pipe (error {})", GetLastError()));
        }
        SetHandleInformation(read, HANDLE_FLAG_INHERIT, 0);

        let caps = SECURITY_CAPABILITIES { AppContainerSid: sid.0, Capabilities: null_mut(), CapabilityCount: 0, Reserved: 0 };
        let handles = [write];
        let mut size = 0usize;
        InitializeProcThreadAttributeList(null_mut(), 2, 0, &mut size);
        let mut buf = vec![0usize; size / size_of::<usize>() + 1];
        let list = buf.as_mut_ptr() as LPPROC_THREAD_ATTRIBUTE_LIST;
        let fail = |what: &str| {
            let e = GetLastError();
            CloseHandle(read);
            CloseHandle(write);
            Err(format!("{what} (error {e})"))
        };
        if InitializeProcThreadAttributeList(list, 2, 0, &mut size) == 0 {
            return fail("could not prepare the sandbox");
        }
        let ok = UpdateProcThreadAttribute(list, 0, PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES as usize,
                                           (&caps as *const SECURITY_CAPABILITIES).cast(), size_of::<SECURITY_CAPABILITIES>(),
                                           null_mut(), null()) != 0
            && UpdateProcThreadAttribute(list, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST as usize, handles.as_ptr().cast(),
                                         size_of_val(&handles), null_mut(), null()) != 0;
        if !ok {
            DeleteProcThreadAttributeList(list);
            return fail("could not prepare the sandbox");
        }
        let mut si: STARTUPINFOEXW = zeroed();
        si.StartupInfo.cb = size_of::<STARTUPINFOEXW>() as u32;
        si.lpAttributeList = list;
        let job = match job() {
            Ok(j) => j,
            Err(e) => {
                DeleteProcThreadAttributeList(list);
                CloseHandle(read);
                CloseHandle(write);
                return Err(e);
            }
        };
        let mut cmd = wide(format!("\"{}\" --sandboxed {}{}", exe.display(), write as usize,
                                   if selftest { " --selftest" } else { "" }));
        let app = wide(exe);
        let cwd = wide(dir);
        let mut pi: PROCESS_INFORMATION = zeroed();
        let started = CreateProcessW(app.as_ptr(), cmd.as_mut_ptr(), null(), null(), TRUE,
                                     EXTENDED_STARTUPINFO_PRESENT | CREATE_SUSPENDED, null(), cwd.as_ptr(),
                                     &si.StartupInfo, &mut pi) != 0;
        DeleteProcThreadAttributeList(list);
        if !started {
            CloseHandle(job);
            return fail("could not start the reader in its sandbox");
        }
        CloseHandle(write);
        if AssignProcessToJobObject(job, pi.hProcess) == 0 {
            let e = GetLastError();
            TerminateProcess(pi.hProcess, 1);
            CloseHandle(pi.hThread);
            CloseHandle(pi.hProcess);
            CloseHandle(read);
            CloseHandle(job);
            return Err(format!("could not put the reader in its job (error {e})"));
        }
        ResumeThread(pi.hThread);
        CloseHandle(pi.hThread);
        Ok(Child { process: pi.hProcess, pipe: read, job })
    }
}
