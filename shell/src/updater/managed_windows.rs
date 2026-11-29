//! Windows half of the policy trust rule (TD-5419): who owns the file, and
//! whether this user could change it.

use std::os::windows::ffi::{OsStrExt, OsStringExt};
use std::path::{Path, PathBuf};
use std::ptr::{null, null_mut};

use windows_sys::Win32::Foundation::{
    CloseHandle, GetLastError, LocalFree, ERROR_ACCESS_DENIED, ERROR_SUCCESS, INVALID_HANDLE_VALUE,
};
use windows_sys::Win32::Security::Authorization::{
    ConvertSidToStringSidW, GetNamedSecurityInfoW, SE_FILE_OBJECT,
};
use windows_sys::Win32::Security::{
    IsWellKnownSid, WinBuiltinAdministratorsSid, WinLocalSystemSid, OWNER_SECURITY_INFORMATION,
    PSECURITY_DESCRIPTOR, PSID,
};
use windows_sys::Win32::Storage::FileSystem::{
    CreateFileW, DELETE, FILE_APPEND_DATA, FILE_SHARE_DELETE, FILE_SHARE_READ, FILE_SHARE_WRITE,
    FILE_WRITE_ATTRIBUTES, FILE_WRITE_DATA, FILE_WRITE_EA, OPEN_EXISTING, WRITE_DAC, WRITE_OWNER,
};
use windows_sys::Win32::System::Com::CoTaskMemFree;
use windows_sys::Win32::UI::Shell::{FOLDERID_ProgramData, SHGetKnownFolderPath};

const TRUSTED_INSTALLER: &str = "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464";

/// Any one of these lets a user replace what the file says.
const CHANGE_RIGHTS: [u32; 7] = [
    FILE_WRITE_DATA,
    FILE_APPEND_DATA,
    FILE_WRITE_EA,
    FILE_WRITE_ATTRIBUTES,
    DELETE,
    WRITE_DAC,
    WRITE_OWNER,
];

/// # Safety
/// `text` must point to a NUL-terminated UTF-16 string.
unsafe fn wide_units<'a>(text: *const u16) -> &'a [u16] {
    let mut len = 0;
    while *text.add(len) != 0 {
        len += 1;
    }
    std::slice::from_raw_parts(text, len)
}

pub fn program_data() -> Option<PathBuf> {
    let mut raw: *mut u16 = null_mut();
    // SAFETY: `raw` receives a string that is ours to free, success or not.
    unsafe {
        let result = SHGetKnownFolderPath(&FOLDERID_ProgramData, 0, null_mut(), &mut raw);
        let dir = (result >= 0 && !raw.is_null())
            .then(|| PathBuf::from(std::ffi::OsString::from_wide(wide_units(raw))));
        CoTaskMemFree(raw.cast());
        dir
    }
}

fn owned_by_the_system(path: &[u16]) -> Result<bool, u32> {
    let mut owner: PSID = null_mut();
    let mut descriptor: PSECURITY_DESCRIPTOR = null_mut();
    // SAFETY: `path` is NUL-terminated. `owner` points into `descriptor`,
    // which is freed only after the last use of both.
    unsafe {
        let status = GetNamedSecurityInfoW(
            path.as_ptr(),
            SE_FILE_OBJECT,
            OWNER_SECURITY_INFORMATION,
            &mut owner,
            null_mut(),
            null_mut(),
            null_mut(),
            &mut descriptor,
        );
        if status != ERROR_SUCCESS {
            return Err(status);
        }
        let mut trusted = !owner.is_null()
            && (IsWellKnownSid(owner, WinLocalSystemSid) != 0
                || IsWellKnownSid(owner, WinBuiltinAdministratorsSid) != 0);
        let mut text: *mut u16 = null_mut();
        if !trusted && !owner.is_null() && ConvertSidToStringSidW(owner, &mut text) != 0 {
            trusted = String::from_utf16_lossy(wide_units(text)) == TRUSTED_INSTALLER;
            LocalFree(text.cast());
        }
        LocalFree(descriptor);
        Ok(trusted)
    }
}

pub fn distrust(path: &Path) -> Option<String> {
    if !path.is_file() {
        return Some("it is not a regular file".into());
    }
    let wide: Vec<u16> = path.as_os_str().encode_wide().chain(Some(0)).collect();
    match owned_by_the_system(&wide) {
        Ok(true) => {}
        Ok(false) => {
            return Some("its owner is not SYSTEM, Administrators or TrustedInstaller".into())
        }
        Err(code) => return Some(format!("it could not be checked: Windows error {code}")),
    }
    for right in CHANGE_RIGHTS {
        // SAFETY: `wide` is NUL-terminated; a handle that opens is closed.
        // Nothing is written: the open itself is the question.
        let refusal = unsafe {
            let handle = CreateFileW(
                wide.as_ptr(),
                right,
                FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                null(),
                OPEN_EXISTING,
                0,
                null_mut(),
            );
            if handle == INVALID_HANDLE_VALUE {
                GetLastError()
            } else {
                CloseHandle(handle);
                return Some("this user can change it".into());
            }
        };
        if refusal != ERROR_ACCESS_DENIED {
            return Some(format!("it could not be checked: Windows error {refusal}"));
        }
    }
    None
}
