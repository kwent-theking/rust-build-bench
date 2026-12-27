//! Whether a file was changed: evidence that its size and modification time,
//! which a copy or a restored backup puts back, can't give.

use std::path::Path;

/// A file's number on its volume and when the file system last changed the
/// file, its contents or its times alike, in nanoseconds since 1970. No copy,
/// archive or backup tool sets that time back.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct FileChange {
    pub id: u64,
    pub time: i64,
}

/// `None` on a file system that isn't known to keep a change time of its own:
/// FAT and exFAT have none, and FUSE and network ones may make one up.
#[cfg(any(target_os = "linux", target_os = "android", target_vendor = "apple"))]
pub fn file_change(path: &Path) -> Option<FileChange> {
    use std::os::unix::{ffi::OsStrExt, fs::MetadataExt};
    let name = std::ffi::CString::new(path.as_os_str().as_bytes()).ok()?;
    let mut info = std::mem::MaybeUninit::<libc::statfs>::uninit();
    // SAFETY: `name` ends in NUL and `info` is writable for the whole call.
    if unsafe { libc::statfs(name.as_ptr(), info.as_mut_ptr()) } != 0 {
        return None;
    }
    // SAFETY: a successful `statfs` filled it in.
    if !keeps_change_times(&unsafe { info.assume_init() }) {
        return None;
    }
    let file = std::fs::metadata(path).ok()?;
    Some(FileChange {
        id: file.ino(),
        time: file
            .ctime()
            .checked_mul(1_000_000_000)?
            .checked_add(file.ctime_nsec())?,
    })
}

#[cfg(any(target_os = "linux", target_os = "android"))]
fn keeps_change_times(volume: &libc::statfs) -> bool {
    // linux/magic.h, and each file system's own header for the rest.
    const KNOWN: [u32; 9] = [
        0xEF53,      // ext2, ext3, ext4
        0x5846_5342, // XFS
        0x9123_683E, // Btrfs
        0xF2F5_2010, // F2FS
        0xCA45_1A4E, // bcachefs
        0x2FC1_2FC1, // ZFS
        0x7366_746E, // NTFS (ntfs3)
        0x0102_1994, // tmpfs
        0x794C_7630, // overlayfs
    ];
    KNOWN.contains(&(volume.f_type as u32))
}

#[cfg(target_vendor = "apple")]
fn keeps_change_times(volume: &libc::statfs) -> bool {
    let name = volume.f_fstypename.map(|unit| unit as u8);
    name.starts_with(b"apfs\0") || name.starts_with(b"hfs\0")
}

/// `None` on a file system that isn't known to keep a change time of its own
/// (FAT, exFAT).
#[cfg(windows)]
pub fn file_change(path: &Path) -> Option<FileChange> {
    use std::os::windows::{fs::OpenOptionsExt, io::AsRawHandle};
    use windows_sys::Win32::Storage::FileSystem::{
        BY_HANDLE_FILE_INFORMATION, FILE_BASIC_INFO, FILE_READ_ATTRIBUTES, FileBasicInfo,
        GetFileInformationByHandle, GetFileInformationByHandleEx, GetVolumeInformationByHandleW,
    };
    /// 1 January 1970 as a `FILETIME`, which counts 100 ns since 1601.
    const UNIX_EPOCH: i64 = 116_444_736_000_000_000;
    let file = std::fs::OpenOptions::new()
        .access_mode(FILE_READ_ATTRIBUTES)
        .open(path)
        .ok()?;
    let handle = file.as_raw_handle();
    let mut volume = [0u16; 16];
    // SAFETY: `file` keeps the handle open, `volume` is writable for the length
    // given, and the other outputs are optional.
    let named = unsafe {
        GetVolumeInformationByHandleW(
            handle,
            std::ptr::null_mut(),
            0,
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            volume.as_mut_ptr(),
            volume.len() as u32,
        )
    };
    let end = volume.iter().position(|&unit| unit == 0)?;
    let volume = String::from_utf16_lossy(&volume[..end]);
    if named == 0 || !matches!(volume.as_str(), "NTFS" | "ReFS") {
        return None;
    }
    let mut times = FILE_BASIC_INFO::default();
    let mut info = BY_HANDLE_FILE_INFORMATION::default();
    // SAFETY: `file` keeps the handle open; both outputs are writable and of
    // the type and size each call fills in.
    let read = unsafe {
        GetFileInformationByHandleEx(
            handle,
            FileBasicInfo,
            (&raw mut times).cast(),
            size_of::<FILE_BASIC_INFO>() as u32,
        ) != 0
            && GetFileInformationByHandle(handle, &mut info) != 0
    };
    if !read || times.ChangeTime <= 0 {
        return None;
    }
    Some(FileChange {
        id: u64::from(info.nFileIndexHigh) << 32 | u64::from(info.nFileIndexLow),
        time: times
            .ChangeTime
            .checked_sub(UNIX_EPOCH)?
            .checked_mul(100)?,
    })
}

#[cfg(not(any(
    target_os = "linux",
    target_os = "android",
    target_vendor = "apple",
    windows
)))]
pub fn file_change(_path: &Path) -> Option<FileChange> {
    None
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        fs,
        time::{Duration, SystemTime, UNIX_EPOCH},
    };

    /// The two ways to put other contents under a file's size and modification
    /// time: written over it, and moved into its place.
    #[test]
    fn restoring_the_modification_time_does_not_hide_a_change() {
        let dir = std::env::temp_dir().join(format!("horizon-file-change-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let (file, other) = (dir.join("file"), dir.join("other"));
        let old = SystemTime::now() - Duration::from_secs(86_400);
        let write = |path: &Path, text: &str| {
            fs::write(path, text).unwrap();
            let open = fs::File::options().write(true).open(path).unwrap();
            open.set_modified(old).unwrap();
        };
        write(&file, "one");
        let Some(first) = file_change(&file) else {
            fs::remove_dir_all(&dir).unwrap();
            // Only a temporary folder on such a file system may say so.
            assert_eq!(std::env::var_os("CI"), None, "no change time here");
            return;
        };
        let now = SystemTime::now().duration_since(UNIX_EPOCH).unwrap();
        let age = now.as_nanos() as i64 - first.time;
        assert!((-1_000_000_000..60_000_000_000).contains(&age), "{age}");
        assert_eq!(file_change(&file), Some(first), "reading changes nothing");

        // Longer than any file system's time step here.
        std::thread::sleep(Duration::from_millis(50));
        write(&file, "two");
        let second = file_change(&file).unwrap();
        assert_ne!(second, first);
        write(&other, "six");
        fs::rename(&other, &file).unwrap();
        assert_ne!(file_change(&file).unwrap(), second);
        assert_eq!(fs::metadata(&file).unwrap().modified().unwrap(), old);
        fs::remove_dir_all(&dir).unwrap();
    }
}
