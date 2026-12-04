// NX Part Backup installer.
//
// One install, then the plug-in comes up with every NX start: no launch script, no shortcut, no
// clicking a menu item to make it load. Two things are written, both into the NX installation's
// own UGII\ugii_env.dat, which Siemens ships exactly for overriding variables and which NX leaves
// alone across maintenance releases:
//
//   USER_STARTUP            full path of the DLL. NX loads it and calls ufsta() at startup, which
//                           is the same entry point the menu action already uses.
//   UGII_CUSTOM_DIRECTORY_FILE
//                           points at a small wrapper file that #includes the stock custom_dirs.dat
//                           and then adds this plug-in's folder. Stock directories stay in the
//                           search path, so any other customization the user has keeps working.
//
// A machine can hold several NX releases side by side (NX 12.0 next to NX 2606, 32- and 64-bit
// installs, a second copy under a different drive). The installer therefore enumerates every NX
// installation it can find - registry first, because that is authoritative, then the usual
// Siemens folders on every fixed drive - and shows them in a check list so the user picks the
// release(s) to touch. Nothing is written until the user confirms.
//
// Everything is reversible: uninstall removes exactly the lines and files this tool added, and the
// original ugii_env.dat is kept in a backup folder before the first change.
//
// Usage:
//   NxPartBackupSetup.exe                 interactive: discover NX installs, let the user choose
//   NxPartBackupSetup.exe --install       install into every detected NX install (no dialog)
//   NxPartBackupSetup.exe --nx=<folder>   restrict to one NX installation
//   NxPartBackupSetup.exe --uninstall     remove everything this tool added
//   NxPartBackupSetup.exe --status        report what is installed, change nothing
//   add --quiet                          no dialogs; results go to the console
//
// Exit codes: 0 success, 1 nothing done / cancelled, 2 bad arguments, 3 environment problem,
//             4 write failed.

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <commctrl.h>
#include <shellapi.h>
#include <shlobj.h>
#include <algorithm>
#include <string>
#include <vector>
#include "resource.h"

namespace {

const wchar_t kTitle[] = L"NX 自动备份 — 安装";
const wchar_t kVersionText[] = L"3.6";
const wchar_t kMarker[] = L"# ==== NX Part Backup (managed block, do not edit) ====";
const wchar_t kMarkerEnd[] = L"# ==== end of NX Part Backup block ====";
const wchar_t kWrapName[] = L"nxpartbackup_custom_dirs.dat";
const wchar_t kWrapHeader[] = L"# NX Part Backup: keep the stock custom_dirs.dat and add this plug-in.";

// ---------------------------------------------------------------- small helpers

// Windows accepts both separators but NX configuration files are compared and printed as text, so
// keep everything backslash-separated and one form only.
std::wstring NormalizeSlashes(const std::wstring& path) {
    std::wstring out(path);
    for (size_t i = 0; i < out.size(); ++i) {
        if (out[i] == L'/') out[i] = L'\\';
    }
    return out;
}

// "D:\Program Files\Siemens\NX 12.0\" and "D:/Program Files/Siemens/NX 12.0" are the same install;
// comparing registry hits with folder hits only works if both are reduced to one canonical form.
// A relative --nx argument is made absolute too, otherwise the same installation could be recorded
// under two different names and a later uninstall would leave a stale entry behind.
std::wstring NormalizeRoot(const std::wstring& path) {
    std::wstring out = NormalizeSlashes(path);
    while (out.size() > 3 && out[out.size() - 1] == L'\\') out.erase(out.size() - 1);
    const DWORD needed = GetFullPathNameW(out.c_str(), 0, NULL, NULL);
    if (needed > 1 && needed < 32760) {
        std::vector<wchar_t> buffer(needed);
        const DWORD length = GetFullPathNameW(out.c_str(), needed, &buffer[0], NULL);
        if (length && length < needed) {
            out.assign(&buffer[0], length);
            while (out.size() > 3 && out[out.size() - 1] == L'\\') out.erase(out.size() - 1);
        }
    }
    return out;
}

std::wstring ExeDirectory() {
    std::vector<wchar_t> buffer(MAX_PATH);
    DWORD length = 0;
    for (;;) {
        length = GetModuleFileNameW(NULL, &buffer[0], static_cast<DWORD>(buffer.size()));
        if (!length) return std::wstring();
        // GetModuleFileNameW returns the full path to the exe; a truncated result fills the buffer
        // exactly, which is indistinguishable from a path that just fits, so always grow on a full
        // buffer and stop only when the length is strictly smaller.
        if (length < buffer.size()) break;
        buffer.resize(buffer.size() * 2);
    }
    std::wstring path(&buffer[0], length);
    const size_t slash = path.find_last_of(L"\\/");
    if (slash == std::wstring::npos) return std::wstring();
    return NormalizeSlashes(path.substr(0, slash));
}

std::wstring Join(const std::wstring& left, const std::wstring& right) {
    if (left.empty()) return right;
    if (right.empty()) return left;
    if (left[left.size() - 1] == L'\\' || left[left.size() - 1] == L'/') return left + right;
    return left + L"\\" + right;
}

bool Exists(const std::wstring& path) {
    return GetFileAttributesW(path.c_str()) != INVALID_FILE_ATTRIBUTES;
}

bool IsDirectory(const std::wstring& path) {
    const DWORD attributes = GetFileAttributesW(path.c_str());
    return attributes != INVALID_FILE_ATTRIBUTES && (attributes & FILE_ATTRIBUTE_DIRECTORY) != 0;
}

bool ReadFileBytes(const std::wstring& path, std::string& data) {
    HANDLE file = CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL,
                              OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    if (file == INVALID_HANDLE_VALUE) return false;
    LARGE_INTEGER size = {};
    if (!GetFileSizeEx(file, &size) || size.QuadPart < 0 || size.QuadPart > (64 << 20)) {
        CloseHandle(file);
        return false;
    }
    data.assign(static_cast<size_t>(size.QuadPart), '\0');
    size_t done = 0;
    while (done < data.size()) {
        DWORD got = 0;
        const DWORD want = static_cast<DWORD>(data.size() - done);
        if (!ReadFile(file, &data[done], want, &got, NULL) || !got) { CloseHandle(file); return false; }
        done += got;
    }
    CloseHandle(file);
    return true;
}

// NX reads these files in the OEM code page. They are pure ASCII apart from comments, and the
// plug-in path may contain non-ASCII characters, so bytes are copied through unchanged and paths
// are written with the ANSI code page exactly like the rest of the file.
//
// A stock NX can ship ugii_env.dat with the read-only attribute set. CreateFileW(CREATE_ALWAYS)
// then fails with ERROR_ACCESS_DENIED even for an elevated process, so clear the attribute first
// and put it back afterwards. The optional error output keeps the real Win32 code alive until the
// caller formats the failure message.
bool WriteFileBytes(const std::wstring& path, const std::string& data, DWORD* error = NULL) {
    if (error) *error = ERROR_SUCCESS;
    DWORD attributes = GetFileAttributesW(path.c_str());
    bool restoreReadOnly = false;
    if (attributes != INVALID_FILE_ATTRIBUTES && (attributes & FILE_ATTRIBUTE_READONLY)) {
        restoreReadOnly = SetFileAttributesW(path.c_str(), attributes & ~FILE_ATTRIBUTE_READONLY) != 0;
    }

    HANDLE file = CreateFileW(path.c_str(), GENERIC_WRITE, 0, NULL, CREATE_ALWAYS,
                              FILE_ATTRIBUTE_NORMAL, NULL);
    if (file == INVALID_HANDLE_VALUE) {
        const DWORD last = GetLastError();
        if (error) *error = last;
        if (restoreReadOnly) SetFileAttributesW(path.c_str(), attributes);
        return false;
    }
    size_t done = 0;
    while (done < data.size()) {
        DWORD wrote = 0;
        const DWORD want = static_cast<DWORD>(data.size() - done);
        if (!WriteFile(file, &data[done], want, &wrote, NULL) || !wrote) {
            const DWORD last = GetLastError();
            if (error) *error = last;
            CloseHandle(file);
            if (restoreReadOnly) SetFileAttributesW(path.c_str(), attributes);
            return false;
        }
        done += wrote;
    }
    FlushFileBuffers(file);
    CloseHandle(file);
    if (restoreReadOnly) SetFileAttributesW(path.c_str(), attributes);
    return true;
}

std::string Narrow(const std::wstring& text) {
    if (text.empty()) return std::string();
    const int size = WideCharToMultiByte(CP_ACP, 0, text.c_str(), static_cast<int>(text.size()),
                                         NULL, 0, NULL, NULL);
    if (size <= 0) return std::string();
    std::string out(static_cast<size_t>(size), '\0');
    WideCharToMultiByte(CP_ACP, 0, text.c_str(), static_cast<int>(text.size()), &out[0], size, NULL, NULL);
    return out;
}

std::wstring Widen(const std::string& text) {
    if (text.empty()) return std::wstring();
    const int size = MultiByteToWideChar(CP_ACP, 0, text.c_str(), static_cast<int>(text.size()), NULL, 0);
    if (size <= 0) return std::wstring();
    std::wstring out(static_cast<size_t>(size), L'\0');
    MultiByteToWideChar(CP_ACP, 0, text.c_str(), static_cast<int>(text.size()), &out[0], size);
    return out;
}

// Splitting and joining must round-trip byte for byte: uninstall has to leave the file exactly as
// it was, and a file that gained or lost trailing newlines on every install would be a slow mess
// for whoever diffs it.
struct Lines {
    std::vector<std::string> items;
    bool trailingNewline;   // file ended with \n
};

Lines SplitLines(const std::string& text) {
    Lines out;
    out.trailingNewline = !text.empty() && text[text.size() - 1] == '\n';
    size_t start = 0;
    while (start <= text.size()) {
        size_t end = text.find('\n', start);
        if (end == std::string::npos) {
            if (start < text.size()) out.items.push_back(text.substr(start));
            break;
        }
        std::string line = text.substr(start, end - start);
        if (!line.empty() && line[line.size() - 1] == '\r') line.erase(line.size() - 1);
        out.items.push_back(line);
        start = end + 1;
    }
    return out;
}

std::string JoinLines(const Lines& lines) {
    std::string out;
    for (size_t i = 0; i < lines.items.size(); ++i) {
        out += lines.items[i];
        if (i + 1 < lines.items.size()) out += "\r\n";
    }
    if (lines.trailingNewline && !lines.items.empty()) out += "\r\n";
    return out;
}

std::string Trim(const std::string& text) {
    size_t first = 0, last = text.size();
    while (first < last && (text[first] == ' ' || text[first] == '\t')) ++first;
    while (last > first && (text[last - 1] == ' ' || text[last - 1] == '\t' || text[last - 1] == '\r')) --last;
    return text.substr(first, last - first);
}

bool StartsWithNoCase(const std::string& text, const std::string& prefix) {
    if (text.size() < prefix.size()) return false;
    for (size_t i = 0; i < prefix.size(); ++i) {
        char a = text[i], b = prefix[i];
        if (a >= 'A' && a <= 'Z') a = static_cast<char>(a - 'A' + 'a');
        if (b >= 'A' && b <= 'Z') b = static_cast<char>(b - 'A' + 'a');
        if (a != b) return false;
    }
    return true;
}

std::wstring Lower(const std::wstring& text) {
    std::wstring out(text);
    for (size_t i = 0; i < out.size(); ++i) {
        if (out[i] >= L'A' && out[i] <= L'Z') out[i] = static_cast<wchar_t>(out[i] - L'A' + L'a');
    }
    return out;
}

// ---------------------------------------------------------------- NX discovery

bool HasEnvFile(const std::wstring& root) {
    return Exists(Join(Join(root, L"UGII"), L"ugii_env.dat"));
}

bool HasSdk(const std::wstring& root) {
    // Only a hint now. Many perfectly usable NX installs (notably NX 12) omit the Open C headers,
    // so uf.h must never be a prerequisite for installing the runtime plug-in.
    return Exists(Join(Join(root, L"UGOPEN"), L"uf.h"));
}

bool LooksLikeNx(const std::wstring& root) {
    if (!HasEnvFile(root)) return false;
    // A real installation launches through NXBIN\ugraf.exe (older releases: UGII\ugraf.exe).
    // The SDK is optional: requiring UGOPEN\uf.h here rejected normal NX 12 installs that simply
    // did not have the development component selected.
    return Exists(Join(Join(root, L"NXBIN"), L"ugraf.exe")) ||
           Exists(Join(Join(root, L"UGII"), L"ugraf.exe")) || HasSdk(root);
}

// Marketing name of the release: "NX 2606" for the year-based numbering, "NX 12.0" for the older
// one. Taken from the executable's own product version, which is the only value that cannot lie
// about what is actually inside the folder.
std::wstring ProductVersion(const std::wstring& exe) {
    DWORD handle = 0;
    const DWORD size = GetFileVersionInfoSizeW(exe.c_str(), &handle);
    if (!size) return std::wstring();
    std::vector<BYTE> data(size);
    if (!GetFileVersionInfoW(exe.c_str(), 0, size, &data[0])) return std::wstring();
    VS_FIXEDFILEINFO* info = NULL;
    UINT length = 0;
    if (!VerQueryValueW(&data[0], L"\\", reinterpret_cast<void**>(&info), &length) || !info) return std::wstring();
    wchar_t text[64];
    swprintf_s(text, L"%u.%u.%u.%u", HIWORD(info->dwProductVersionMS), LOWORD(info->dwProductVersionMS),
               HIWORD(info->dwProductVersionLS), LOWORD(info->dwProductVersionLS));
    return text;
}

std::wstring FriendlyVersion(const std::wstring& product) {
    if (product.empty()) return L"版本未知";
    std::vector<std::wstring> parts;
    size_t start = 0;
    for (;;) {
        const size_t dot = product.find(L'.', start);
        parts.push_back(product.substr(start, dot == std::wstring::npos ? std::wstring::npos : dot - start));
        if (dot == std::wstring::npos) break;
        start = dot + 1;
    }
    if (parts.empty()) return L"版本未知";
    if (parts[0].size() == 4) return L"NX " + parts[0];
    if (parts.size() >= 2) return L"NX " + parts[0] + L"." + parts[1];
    return L"NX " + parts[0];
}

std::wstring VersionOf(const std::wstring& root) {
    std::wstring exe = Join(Join(root, L"NXBIN"), L"ugraf.exe");
    if (!Exists(exe)) exe = Join(Join(root, L"UGII"), L"ugraf.exe");
    if (!Exists(exe)) exe = Join(Join(root, L"NXBIN"), L"ugraf.dll");
    return FriendlyVersion(ProductVersion(exe));
}

// Registry is the authoritative source: every NX install records UGII_BASE_DIR, but under a key
// whose name differs per release ("Designcenter 2606", "NX 12.0", "NX 2606"), so the tree is
// walked instead of guessing key names. Both registry views are walked from the top because a
// 32-bit NX writes into the WOW6432Node view.
void ScanRegistryKey(HKEY hive, const std::wstring& path, int depth, REGSAM view,
                     std::vector<std::wstring>& out) {
    HKEY key = NULL;
    if (RegOpenKeyExW(hive, path.c_str(), 0, KEY_READ | view, &key) != ERROR_SUCCESS) return;
    wchar_t value[1024] = {};
    DWORD size = sizeof(value) - sizeof(value[0]);
    DWORD type = 0;
    if (RegQueryValueExW(key, L"UGII_BASE_DIR", NULL, &type, reinterpret_cast<LPBYTE>(value), &size) ==
            ERROR_SUCCESS && (type == REG_SZ || type == REG_EXPAND_SZ) && value[0]) {
        out.push_back(value);
    }
    if (depth > 0) {
        for (DWORD index = 0;; ++index) {
            wchar_t name[256] = {};
            DWORD nameSize = sizeof(name) / sizeof(name[0]);
            FILETIME written = {};
            if (RegEnumKeyExW(key, index, name, &nameSize, NULL, NULL, NULL, &written) != ERROR_SUCCESS) break;
            ScanRegistryKey(hive, path + L"\\" + name, depth - 1, view, out);
        }
    }
    RegCloseKey(key);
}

void ScanRegistryTree(HKEY hive, const std::wstring& path, std::vector<std::wstring>& out) {
    ScanRegistryKey(hive, path, 3, 0, out);
    ScanRegistryKey(hive, path, 3, KEY_WOW64_32KEY, out);
}

void ScanFolder(const std::wstring& parent, std::vector<std::wstring>& out) {
    WIN32_FIND_DATAW data = {};
    HANDLE find = FindFirstFileW(Join(parent, L"*").c_str(), &data);
    if (find == INVALID_HANDLE_VALUE) return;
    do {
        if (!(data.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY)) continue;
        if (wcscmp(data.cFileName, L".") == 0 || wcscmp(data.cFileName, L"..") == 0) continue;
        out.push_back(Join(parent, data.cFileName));
    } while (FindNextFileW(find, &data));
    FindClose(find);
}

// Installs that were moved or copied after being installed are missing from the registry, so the
// conventional Siemens folders are checked as well. Only fixed drives: probing removable or network
// media on every start of the installer would make it hang.
void ScanDrives(std::vector<std::wstring>& out) {
    const DWORD mask = GetLogicalDrives();
    for (int letter = 0; letter < 26; ++letter) {
        if (!(mask & (1u << letter))) continue;
        wchar_t root[4] = {static_cast<wchar_t>(L'A' + letter), L':', L'\\', 0};
        if (GetDriveTypeW(root) != DRIVE_FIXED) continue;
        const std::wstring base(root);
        const wchar_t* relatives[] = {L"Siemens", L"Program Files\\Siemens", L"Program Files (x86)\\Siemens",
                                      L"Apps\\Siemens", L"UGS", L"Program Files\\UGS"};
        for (const wchar_t* relative : relatives) ScanFolder(Join(base, relative), out);
    }
    const wchar_t* programFiles[] = {L"ProgramFiles", L"ProgramFiles(x86)", L"ProgramW6432"};
    for (const wchar_t* name : programFiles) {
        std::vector<wchar_t> buffer(MAX_PATH);
        const DWORD length = GetEnvironmentVariableW(name, &buffer[0], static_cast<DWORD>(buffer.size()));
        if (!length || length >= buffer.size()) continue;
        ScanFolder(Join(std::wstring(&buffer[0], length), L"Siemens"), out);
    }
}

struct NxInstall {
    std::wstring root;
    std::wstring version;
    bool installed;             // this tool already has lines in that installation's ugii_env.dat
};

// ---------------------------------------------------------------- install state

struct Installed {
    Installed() : userStartup(false), customDirs(false) {}
    bool userStartup;
    bool customDirs;
    std::wstring startupValue;
    std::wstring customDirsValue;
};

std::string MarkerLine() { return Narrow(kMarker); }
std::string MarkerEndLine() { return Narrow(kMarkerEnd); }

// A block written by this tool is removed line by line, so a half-written or hand-edited file
// never accumulates stale lines.
void StripBlock(Lines& document, bool& found) {
    std::vector<std::string>& lines = document.items;
    const std::string begin = MarkerLine(), end = MarkerEndLine();
    std::vector<std::string> kept;
    bool inside = false;
    found = false;
    for (size_t i = 0; i < lines.size(); ++i) {
        const std::string trimmed = Trim(lines[i]);
        if (trimmed == begin) { inside = true; found = true; continue; }
        if (inside && trimmed == end) { inside = false; continue; }
        if (inside) continue;
        kept.push_back(lines[i]);
    }
    lines.swap(kept);
}

Installed Inspect(const Lines& document) {
    const std::vector<std::string>& lines = document.items;
    Installed state;
    const std::string begin = MarkerLine(), end = MarkerEndLine();
    bool inside = false;
    for (size_t i = 0; i < lines.size(); ++i) {
        const std::string trimmed = Trim(lines[i]);
        if (trimmed == begin) { inside = true; continue; }
        if (inside && trimmed == end) { inside = false; continue; }
        if (!inside) continue;
        if (StartsWithNoCase(trimmed, "USER_STARTUP=")) {
            state.userStartup = true;
            state.startupValue = Widen(trimmed.substr(13));
        } else if (StartsWithNoCase(trimmed, "UGII_CUSTOM_DIRECTORY_FILE=")) {
            state.customDirs = true;
            state.customDirsValue = Widen(trimmed.substr(26));
        }
    }
    return state;
}

Installed InspectInstall(const std::wstring& root) {
    std::string data;
    if (!ReadFileBytes(Join(Join(root, L"UGII"), L"ugii_env.dat"), data)) return Installed();
    return Inspect(SplitLines(data));
}

// Enumerates every NX installation on the machine, registry hits first. Results are unique by
// canonical path, because a folder found both ways is still one installation.
std::vector<NxInstall> Discover() {
    std::vector<std::wstring> candidates;
    ScanRegistryTree(HKEY_LOCAL_MACHINE, L"SOFTWARE\\Siemens", candidates);
    ScanRegistryTree(HKEY_LOCAL_MACHINE, L"SOFTWARE\\Unigraphics Solutions", candidates);
    ScanRegistryTree(HKEY_CURRENT_USER, L"SOFTWARE\\Siemens", candidates);
    ScanRegistryTree(HKEY_CURRENT_USER, L"SOFTWARE\\Unigraphics Solutions", candidates);
    // Whatever NX is currently pointing at, even if its registry entry was cleaned.
    std::vector<wchar_t> buffer(1024);
    const DWORD length = GetEnvironmentVariableW(L"UGII_BASE_DIR", &buffer[0], static_cast<DWORD>(buffer.size()));
    if (length && length < buffer.size()) candidates.push_back(std::wstring(&buffer[0], length));
    ScanDrives(candidates);

    std::vector<NxInstall> installs;
    std::vector<std::wstring> seen;
    for (size_t i = 0; i < candidates.size(); ++i) {
        const std::wstring root = NormalizeRoot(candidates[i]);
        if (root.size() < 3 || !LooksLikeNx(root)) continue;
        const std::wstring key = Lower(root);
        if (std::find(seen.begin(), seen.end(), key) != seen.end()) continue;
        seen.push_back(key);
        NxInstall install;
        install.root = root;
        install.version = VersionOf(root);
        install.installed = InspectInstall(root).userStartup;
        installs.push_back(install);
    }
    // Newest release first: that is the one people want when they only have one modern NX.
    std::sort(installs.begin(), installs.end(), [](const NxInstall& a, const NxInstall& b) {
        if (a.version != b.version) return a.version > b.version;
        return Lower(a.root) < Lower(b.root);
    });
    return installs;
}

// The permanent home of the payload. Somewhere under the user's own profile, so no elevation is
// needed and an NX uninstall does not take the plug-in with it. One copy serves every NX release on
// the machine; only its path is written into each installation.
std::wstring InstallDirectory() {
    std::vector<wchar_t> buffer(MAX_PATH);
    if (FAILED(SHGetFolderPathW(NULL, CSIDL_LOCAL_APPDATA, NULL, 0, &buffer[0]))) {
        return Join(ExeDirectory(), L"installed");
    }
    return Join(Join(std::wstring(&buffer[0]), L"NxPartBackup"), L"installed");
}

bool EnsureDirectory(const std::wstring& path) {
    if (IsDirectory(path)) return true;
    const int rc = SHCreateDirectoryExW(NULL, path.c_str(), NULL);
    return rc == ERROR_SUCCESS || rc == ERROR_ALREADY_EXISTS || IsDirectory(path);
}

std::wstring BackupDirectory() {
    std::vector<wchar_t> buffer(MAX_PATH);
    if (FAILED(SHGetFolderPathW(NULL, CSIDL_LOCAL_APPDATA, NULL, 0, &buffer[0]))) {
        return ExeDirectory();
    }
    std::wstring base = Join(std::wstring(&buffer[0]), L"NxPartBackup");
    CreateDirectoryW(base.c_str(), NULL);
    std::wstring backup = Join(base, L"install-backup");
    CreateDirectoryW(backup.c_str(), NULL);
    return backup;
}

// One pristine copy per installation, named after the installation, because two NX releases each
// have their own ugii_env.dat and a single "ugii_env.dat.original" would be overwritten by the
// second install and then restore the wrong file.
bool SaveBackup(const std::wstring& root, const std::string& data) {
    const std::wstring backup = BackupDirectory();
    if (backup.empty()) return false;
    std::wstring label = root;
    for (size_t i = 0; i < label.size(); ++i) {
        if (label[i] == L':' || label[i] == L'\\' || label[i] == L'/' || label[i] == L' ') label[i] = L'_';
    }
    const std::wstring target = Join(backup, L"ugii_env." + label + L".original");
    if (Exists(target)) return true;
    return WriteFileBytes(target, data);
}

// ---------------------------------------------------------------- install record
//
// Which installations point at the shared payload. Discovery alone is not enough to decide when the
// payload can go: an installation that was moved, or one under a folder the scan does not know,
// still has USER_STARTUP in its ugii_env.dat, and deleting the DLL underneath it would leave that
// NX starting with a broken customization and no visible error. A tiny record file keeps the exact
// list of roots this tool wrote to.

std::wstring RecordPath() {
    return Join(InstallDirectory(), L"installed-roots.txt");
}

std::vector<std::wstring> ReadRecords() {
    std::vector<std::wstring> roots;
    std::string data;
    if (!ReadFileBytes(RecordPath(), data)) return roots;
    const Lines lines = SplitLines(data);
    for (size_t i = 0; i < lines.items.size(); ++i) {
        const std::string line = Trim(lines.items[i]);
        if (line.empty()) continue;
        roots.push_back(Widen(line));
    }
    return roots;
}

bool WriteRecords(const std::vector<std::wstring>& roots) {
    std::string data;
    for (size_t i = 0; i < roots.size(); ++i) data += Narrow(roots[i]) + "\r\n";
    return WriteFileBytes(RecordPath(), data);
}

void AddRecord(const std::wstring& root) {
    std::vector<std::wstring> roots = ReadRecords();
    for (size_t i = 0; i < roots.size(); ++i) {
        if (Lower(NormalizeRoot(roots[i])) == Lower(root)) return;
    }
    roots.push_back(root);
    if (!EnsureDirectory(InstallDirectory())) return;
    WriteRecords(roots);
}

void RemoveRecord(const std::wstring& root) {
    const std::vector<std::wstring> roots = ReadRecords();
    std::vector<std::wstring> kept;
    for (size_t i = 0; i < roots.size(); ++i) {
        if (Lower(NormalizeRoot(roots[i])) == Lower(root)) continue;
        kept.push_back(roots[i]);
    }
    if (!kept.empty()) WriteRecords(kept);
    else DeleteFileW(RecordPath().c_str());
}

// A recorded root only counts while its ugii_env.dat still points at our payload; if the user took
// the block out by hand, it must not keep the payload alive forever.
bool StillPointsAtPayload(const std::wstring& root) {
    if (!HasEnvFile(root)) return false;
    const Installed state = InspectInstall(root);
    if (!state.userStartup) return false;
    const std::wstring dll = Lower(Join(Join(InstallDirectory(), L"startup"), L"NxPartBackup.dll"));
    return Lower(state.startupValue).find(dll) != std::wstring::npos;
}

// ---------------------------------------------------------------- messages

// Silent mode exists for two reasons: it lets the build verify the installer without a human
// clicking a dialog, and it lets someone deploy or remove the plug-in from a script.
bool gQuiet = false;

void WriteConsole(const std::wstring& text) {
    // Always echo when there is a console attached, so --quiet is usable from a build script while
    // still printing nothing intrusive in the GUI case (no console -> handle is invalid).
    const std::string line = Narrow(text) + "\r\n";
    HANDLE out = GetStdHandle(STD_OUTPUT_HANDLE);
    if (out && out != INVALID_HANDLE_VALUE) {
        DWORD wrote = 0;
        WriteFile(out, line.data(), static_cast<DWORD>(line.size()), &wrote, NULL);
    }
}

void Info(const std::wstring& text) {
    if (gQuiet) { WriteConsole(text); return; }
    MessageBoxW(NULL, text.c_str(), kTitle, MB_OK | MB_ICONINFORMATION);
}

void Fail(const std::wstring& text) {
    if (gQuiet) { WriteConsole(L"ERROR: " + text); return; }
    MessageBoxW(NULL, text.c_str(), kTitle, MB_OK | MB_ICONERROR);
}

// ---------------------------------------------------------------- operations

struct Outcome {
    Outcome() : ok(false), changed(false), denied(false) {}
    bool ok;
    bool changed;               // something was actually written
    bool denied;                // failed only because of permissions
    std::wstring message;
};

std::wstring EnvPath(const std::wstring& root) {
    return Join(Join(root, L"UGII"), L"ugii_env.dat");
}

bool EnvWritable(const std::wstring& root) {
    HANDLE file = CreateFileW(EnvPath(root).c_str(), GENERIC_WRITE, FILE_SHARE_READ, NULL,
                              OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    if (file == INVALID_HANDLE_VALUE) return false;
    CloseHandle(file);
    return true;
}

Outcome InstallInto(const std::wstring& root) {
    Outcome result;
    if (!HasEnvFile(root)) {
        result.message = L"找不到 NX 环境文件：\n" + EnvPath(root);
        return result;
    }
    if (!LooksLikeNx(root)) {
        result.message = L"这个目录不像 NX 安装目录（找不到 UGII\\ugii_env.dat，或缺少 NXBIN\\ugraf.exe / UGII\\ugraf.exe）：\n" + root;
        return result;
    }

    // The DLL must end up somewhere permanent. Loading it straight from next to the installer would
    // break the moment the user deletes the unpacked archive - NX would then start without the
    // plug-in and with no visible error.
    std::wstring source = Join(ExeDirectory(), L"NxPartBackup.dll");
    if (!Exists(source)) source = Join(Join(ExeDirectory(), L"startup"), L"NxPartBackup.dll");
    if (!Exists(source)) {
        result.message = L"安装包不完整：找不到 NxPartBackup.dll。\n\n"
                         L"已查找：\n  " + ExeDirectory() + L"\\NxPartBackup.dll\n  " +
                         Join(ExeDirectory(), L"startup") + L"\\NxPartBackup.dll\n\n"
                         L"请把整个压缩包解压后再运行安装程序。";
        return result;
    }
    const std::wstring menuSource = Join(Join(ExeDirectory(), L"startup"), L"NxPartBackup.men");
    if (!Exists(menuSource)) {
        result.message = L"安装包不完整：找不到 startup\\NxPartBackup.men。\n\n"
                         L"请把整个压缩包解压后再运行安装程序。";
        return result;
    }

    const std::wstring target = InstallDirectory();
    const std::wstring startupDir = Join(target, L"startup");
    if (!EnsureDirectory(target) || !EnsureDirectory(startupDir)) {
        result.message = L"无法创建安装目录：\n" + target;
        return result;
    }
    const std::wstring dll = Join(startupDir, L"NxPartBackup.dll");
    const std::wstring menu = Join(startupDir, L"NxPartBackup.men");
    if (!CopyFileW(source.c_str(), dll.c_str(), FALSE) || !CopyFileW(menuSource.c_str(), menu.c_str(), FALSE)) {
        result.denied = GetLastError() == ERROR_ACCESS_DENIED;
        result.message = L"无法复制文件到安装目录：\n" + target + L"\n\n可能是文件被占用或权限不足。";
        return result;
    }

    std::string original;
    if (!ReadFileBytes(EnvPath(root), original)) {
        result.denied = GetLastError() == ERROR_ACCESS_DENIED;
        result.message = L"读不到 NX 的环境文件：\n" + EnvPath(root);
        return result;
    }
    if (!SaveBackup(root, original)) {
        result.message = L"无法备份 NX 环境文件，这个版本没有做任何修改。";
        return result;
    }

    Lines document = SplitLines(original);
    bool hadBlock = false;
    StripBlock(document, hadBlock);

    // The wrapper keeps the stock custom_dirs.dat in the search path. Writing our own file instead
    // of editing the stock one means a later NX repair or reinstall cannot silently drop the plug-in
    // directory list, and the stock file stays editable by whoever owns it. It lives per
    // installation, so uninstalling one release cannot break another.
    const std::wstring wrapPath = Join(Join(root, L"UGII"), kWrapName);
    const std::wstring stockDirs = Join(Join(Join(root, L"UGII"), L"menus"), L"custom_dirs.dat");
    std::string wrapper = Narrow(kWrapHeader) + "\r\n";
    if (Exists(stockDirs)) wrapper += "#include " + Narrow(stockDirs) + "\r\n";
    // The plug-in's own folder, which holds startup\NxPartBackup.men. NX scans <custom dir>\startup
    // for menu files, which is exactly the layout the install created.
    wrapper += Narrow(target) + "\r\n";
    DWORD writeError = ERROR_SUCCESS;
    if (!WriteFileBytes(wrapPath, wrapper, &writeError)) {
        result.denied = writeError == ERROR_ACCESS_DENIED;
        result.message = L"无法写入菜单目录文件：\n" + wrapPath + L"\n\n可能是权限不足或文件被占用（错误码 " +
                         std::to_wstring(writeError) + L"）。";
        return result;
    }

    // Values are quoted: NX stops reading an unquoted value at the first space, which would cut a
    // path like "D:\Program Files\..." down to "D:\Program" (measured with env_print.exe).
    document.items.push_back(Narrow(kMarker));
    document.items.push_back("USER_STARTUP=\"" + Narrow(dll) + "\"");
    document.items.push_back("UGII_CUSTOM_DIRECTORY_FILE=\"" + Narrow(wrapPath) + "\"");
    document.items.push_back(Narrow(kMarkerEnd));

    const std::string updated = JoinLines(document);
    result.changed = updated != original;
    if (result.changed && !WriteFileBytes(EnvPath(root), updated, &writeError)) {
        result.denied = writeError == ERROR_ACCESS_DENIED;
        result.message = L"无法写入 NX 环境文件：\n" + EnvPath(root) +
                         L"\n\n可能是权限不足或文件被占用（错误码 " + std::to_wstring(writeError) + L"）。";
        return result;
    }
    result.ok = true;
    result.message = result.changed ? L"已安装" : L"已是最新状态";
    AddRecord(root);
    return result;
}

// True while any installation still points at the shared payload. The record is authoritative;
// discovery is added on top so an install done by an older build (which kept no record) is still
// detected.
bool PayloadInUse() {
    const std::vector<std::wstring> records = ReadRecords();
    for (size_t i = 0; i < records.size(); ++i) {
        if (StillPointsAtPayload(records[i])) return true;
    }
    const std::vector<NxInstall> installs = Discover();
    for (size_t i = 0; i < installs.size(); ++i) {
        if (StillPointsAtPayload(installs[i].root)) return true;
    }
    return false;
}

Outcome UninstallFrom(const std::wstring& root) {
    Outcome result;
    if (!HasEnvFile(root)) {
        result.message = L"找不到 NX 环境文件：\n" + EnvPath(root);
        return result;
    }
    std::string original;
    if (!ReadFileBytes(EnvPath(root), original)) {
        result.denied = GetLastError() == ERROR_ACCESS_DENIED;
        result.message = L"读不到 NX 的环境文件：\n" + EnvPath(root);
        return result;
    }
    Lines document = SplitLines(original);
    bool hadBlock = false;
    StripBlock(document, hadBlock);

    const std::wstring wrapPath = Join(Join(root, L"UGII"), kWrapName);
    const bool hadWrapper = Exists(wrapPath);
    if (hadWrapper) DeleteFileW(wrapPath.c_str());

    if (hadBlock) {
        const std::string updated = JoinLines(document);
        DWORD unlinkError = ERROR_SUCCESS;
        if (!WriteFileBytes(EnvPath(root), updated, &unlinkError)) {
            result.denied = unlinkError == ERROR_ACCESS_DENIED;
            result.message = L"无法写入 NX 环境文件，这个版本没有卸载成功：\n" + EnvPath(root) +
                             L"\n（错误码 " + std::to_wstring(unlinkError) + L"）";
            return result;
        }
    }

    // The shared payload goes too, but only once nothing points at it any more: uninstalling one of
    // several NX releases must not leave the others loading a deleted DLL.
    RemoveRecord(root);
    if (!PayloadInUse()) {
        const std::wstring installed = InstallDirectory();
        const std::wstring installedStartup = Join(installed, L"startup");
        // Only the two files this tool placed there: if anything else ended up in that folder, leave
        // it alone rather than deleting a directory that is not ours.
        DeleteFileW(Join(installedStartup, L"NxPartBackup.dll").c_str());
        DeleteFileW(Join(installedStartup, L"NxPartBackup.men").c_str());
        RemoveDirectoryW(installedStartup.c_str());
        RemoveDirectoryW(installed.c_str());
    }

    result.ok = true;
    result.changed = hadBlock || hadWrapper;
    result.message = result.changed ? L"已卸载" : L"本来就没有安装";
    return result;
}

// ---------------------------------------------------------------- interactive install

struct DialogState {
    std::vector<NxInstall> installs;
    bool busy;
};

// The dialog template is laid out in dialog units, whose size depends on the font and the display
// DPI (for 9pt "Microsoft YaHei UI" one unit is roughly 1.5 px at 100%). Positioning controls with
// raw pixels therefore overlaps the template's own controls, so every metric below is expressed in
// dialog units and converted through MapDialogRect - the only conversion that matches what rc.exe
// meant when it wrote the template.
void LayoutDialog(HWND dialog) {
    RECT client = {};
    if (!GetClientRect(dialog, &client)) return;
    const int width = client.right - client.left;
    const int height = client.bottom - client.top;

    RECT unit = {0, 0, 1, 1};
    if (!MapDialogRect(dialog, &unit)) return;
    const int ux = unit.right > 0 ? unit.right : 1;
    const int uy = unit.bottom > 0 ? unit.bottom : 1;

    const int marginX = 12 * ux;
    const int marginY = 12 * uy;
    const int buttonHeight = 16 * uy;
    const int buttonWidth = 62 * ux;
    const int hintHeight = 26 * uy;
    const int gap = 5 * uy;
    const int listTop = 26 * uy;

    const int buttonTop = height - marginY - buttonHeight;
    const int hintTop = buttonTop - gap - hintHeight;
    const int listBottom = hintTop - gap;
    const int listHeight = listBottom > listTop + 40 * uy ? listBottom - listTop : 40 * uy;

    HWND list = GetDlgItem(dialog, IDC_INSTALL_LIST);
    if (list) {
        MoveWindow(list, marginX, listTop, width - marginX * 2, listHeight, TRUE);
        // Column widths come from the list's own client area: the control subtracts its border and
        // the scrollbar from what is left for columns, and using the outer width instead leaves a
        // visible strip of empty cells along the right edge.
        RECT inner = {};
        GetClientRect(list, &inner);
        const int columns = inner.right - inner.left;
        if (columns > 200) {
            const int version = 90 * ux;
            const int status = 62 * ux;
            ListView_SetColumnWidth(list, 0, version);
            ListView_SetColumnWidth(list, 2, status);
            ListView_SetColumnWidth(list, 1, columns - version - status - 2);
        }
    }
    HWND hint = GetDlgItem(dialog, IDC_INSTALL_HINT);
    if (hint) MoveWindow(hint, marginX, hintTop, width - marginX * 2, hintHeight, TRUE);

    // Right to left: Close, Uninstall, Install, so the primary action sits next to the closing
    // button where people expect it. "Rescan" stays alone on the left, out of the action row.
    struct Placed { int id; bool alignRight; } buttons[] = {
        {IDCANCEL, true}, {IDC_INSTALL_REMOVE, true}, {IDC_INSTALL_GO, true}, {IDC_INSTALL_RESCAN, false}};
    int x = width - marginX;
    for (int i = 0; i < 4; ++i) {
        HWND control = GetDlgItem(dialog, buttons[i].id);
        if (!control) continue;
        if (buttons[i].alignRight) {
            x -= buttonWidth;
            MoveWindow(control, x, buttonTop, buttonWidth, buttonHeight, TRUE);
            x -= gap;
        } else {
            MoveWindow(control, marginX, buttonTop, buttonWidth, buttonHeight, TRUE);
        }
    }
}

bool ItemChecked(HWND list, int item) {
    return ((ListView_GetItemState(list, item, LVIS_STATEIMAGEMASK) >> 12) == 2);
}

void SetItemChecked(HWND list, int item, bool checked) {
    ListView_SetItemState(list, item, INDEXTOSTATEIMAGEMASK(checked ? 2 : 1), LVIS_STATEIMAGEMASK);
}

int CheckedCount(HWND list) {
    const int count = ListView_GetItemCount(list);
    int total = 0;
    for (int i = 0; i < count; ++i) {
        if (ItemChecked(list, i)) ++total;
    }
    return total;
}

void UpdateHint(HWND dialog, DialogState* state) {
    HWND list = GetDlgItem(dialog, IDC_INSTALL_LIST);
    std::wstring text;
    const int total = static_cast<int>(state->installs.size());
    if (total == 0) {
        text = L"没有检测到 NX 安装。可以点「重新检测」，或者用命令行 --nx=\"NX 安装目录\" 指定。";
    } else {
        const int checked = CheckedCount(list);
        text = L"共检测到 " + std::to_wstring(total) + L" 个 NX 安装，已勾选 " + std::to_wstring(checked) +
               L" 个。「安装」写入勾选的版本，「卸载」清除勾选的版本。";
        if (state->installs.size() > 1) text += L"\n多个版本同时存在时只会动勾选的那些，其余保持原样。";
    }
    SetDlgItemTextW(dialog, IDC_INSTALL_HINT, text.c_str());
    EnableWindow(GetDlgItem(dialog, IDC_INSTALL_GO), !state->busy && CheckedCount(list) > 0);
    EnableWindow(GetDlgItem(dialog, IDC_INSTALL_REMOVE), !state->busy && CheckedCount(list) > 0);
    EnableWindow(GetDlgItem(dialog, IDC_INSTALL_RESCAN), !state->busy);
}

void FillList(HWND dialog, DialogState* state) {
    HWND list = GetDlgItem(dialog, IDC_INSTALL_LIST);
    ListView_DeleteAllItems(list);
    // With exactly one installation there is nothing to choose, so it starts checked; with several,
    // the choice belongs to the user and nothing is pre-selected except releases already carrying
    // this tool (leaving those checked makes a re-install idempotent).
    const bool autoCheck = state->installs.size() == 1;
    for (size_t i = 0; i < state->installs.size(); ++i) {
        const NxInstall& install = state->installs[i];
        LVITEMW item = {};
        item.mask = LVIF_TEXT;
        item.iItem = static_cast<int>(i);
        item.pszText = const_cast<wchar_t*>(install.version.c_str());
        const int row = ListView_InsertItem(list, &item);
        ListView_SetItemText(list, row, 1, const_cast<wchar_t*>(install.root.c_str()));
        const wchar_t* status = install.installed ? L"已安装" : L"未安装";
        ListView_SetItemText(list, row, 2, const_cast<wchar_t*>(status));
        SetItemChecked(list, row, install.installed || autoCheck);
    }
    UpdateHint(dialog, state);
}

std::wstring ReportTitle(bool install) {
    return install ? L"安装结果" : L"卸载结果";
}

void Report(HWND dialog, const std::wstring& text) {
    if (gQuiet) { WriteConsole(text); return; }
    MessageBoxW(dialog, text.c_str(), kTitle, MB_OK | (text.find(L"失败") != std::wstring::npos ? MB_ICONWARNING
                                                                                                : MB_ICONINFORMATION));
}

// Runs install or uninstall over the checked rows. Serial by design: these are a handful of small
// file edits, and doing them one at a time keeps the per-release result readable.
void ApplyChecked(HWND dialog, DialogState* state, bool install) {
    HWND list = GetDlgItem(dialog, IDC_INSTALL_LIST);
    const int count = ListView_GetItemCount(list);
    std::vector<size_t> targets;
    for (int i = 0; i < count; ++i) {
        if (ItemChecked(list, i)) targets.push_back(static_cast<size_t>(i));
    }
    if (targets.empty()) return;

    state->busy = true;
    UpdateHint(dialog, state);

    std::wstring text;
    int okCount = 0, deniedCount = 0;
    for (size_t i = 0; i < targets.size(); ++i) {
        const NxInstall& target = state->installs[targets[i]];
        const Outcome result = install ? InstallInto(target.root) : UninstallFrom(target.root);
        if (result.ok) ++okCount;
        if (result.denied) ++deniedCount;
        text += L"【" + target.version + L"】" + target.root + L"\n    " + result.message + L"\n\n";
    }

    state->busy = false;

    if (deniedCount) {
        text += L"有 " + std::to_wstring(deniedCount) + L" 个版本因为权限不足没有成功。\n"
                L"可以关闭本窗口，右键 NxPartBackupSetup.exe 选「以管理员身份运行」，再试一次。";
    } else if (okCount == static_cast<int>(targets.size())) {
        text += install ? L"以后直接双击 NX 图标启动，备份会跟着自动加载，不需要任何启动脚本。\n"
                          L"第一次进入 NX 后，在菜单栏「NX Backup」→「Backup Settings...」里"
                          L"勾上「启用定时备份」并设好备份目录。"
                        : L"下次启动这些版本的 NX 就不会再加载本工具。\n备份数据和日志都还在，没有被删除。";
    }
    Report(dialog, (install ? L"安装完成。\n\n" : L"卸载完成。\n\n") + text);

    // Re-discover: the install state column and the auto-check rules depend on it.
    state->installs = Discover();
    FillList(dialog, state);
}

INT_PTR CALLBACK InstallDialogProc(HWND dialog, UINT message, WPARAM wParam, LPARAM lParam) {
    DialogState* state = reinterpret_cast<DialogState*>(GetWindowLongPtrW(dialog, DWLP_USER));
    switch (message) {
        case WM_INITDIALOG: {
            state = reinterpret_cast<DialogState*>(lParam);
            SetWindowLongPtrW(dialog, DWLP_USER, reinterpret_cast<LONG_PTR>(state));
            SetWindowTextW(dialog, (std::wstring(L"NX 自动备份 ") + kVersionText + L" — 安装").c_str());
            HWND list = GetDlgItem(dialog, IDC_INSTALL_LIST);
            ListView_SetExtendedListViewStyle(list, LVS_EX_CHECKBOXES | LVS_EX_FULLROWSELECT |
                                                        LVS_EX_GRIDLINES | LVS_EX_DOUBLEBUFFER);
            struct Column { const wchar_t* text; int width; } columns[] = {
                {L"版本", 84}, {L"安装目录", 196}, {L"状态", 58}};
            for (int i = 0; i < 3; ++i) {
                LVCOLUMNW column = {};
                column.mask = LVCF_TEXT | LVCF_WIDTH | LVCF_SUBITEM;
                column.pszText = const_cast<wchar_t*>(columns[i].text);
                column.cx = columns[i].width;
                column.iSubItem = i;
                ListView_InsertColumn(list, i, &column);
            }
            LayoutDialog(dialog);
            FillList(dialog, state);
            return TRUE;
        }
        case WM_NOTIFY: {
            const LPNMHDR header = reinterpret_cast<LPNMHDR>(lParam);
            if (header && header->idFrom == IDC_INSTALL_LIST && header->code == LVN_ITEMCHANGED && state) {
                UpdateHint(dialog, state);
            }
            return FALSE;
        }
        case WM_GETMINMAXINFO: {
            // Keep the button row and the list usable: below this the two would overlap.
            MINMAXINFO* limits = reinterpret_cast<MINMAXINFO*>(lParam);
            RECT unit = {0, 0, 12, 12};
            if (!MapDialogRect(dialog, &unit)) { unit.right = 90; unit.bottom = 195; }
            limits->ptMinTrackSize.x = unit.right * 26;
            limits->ptMinTrackSize.y = unit.bottom * 17;
            return TRUE;
        }
        case WM_SIZE: {
            LayoutDialog(dialog);
            return TRUE;
        }
        case WM_COMMAND: {
            const int id = LOWORD(wParam);
            if (id == IDCANCEL || id == IDOK) {
                EndDialog(dialog, IDCANCEL);
                return TRUE;
            }
            if (!state) return FALSE;
            if (id == IDC_INSTALL_RESCAN) {
                state->installs = Discover();
                FillList(dialog, state);
                return TRUE;
            }
            if (id == IDC_INSTALL_GO) {
                ApplyChecked(dialog, state, true);
                return TRUE;
            }
            if (id == IDC_INSTALL_REMOVE) {
                ApplyChecked(dialog, state, false);
                return TRUE;
            }
            return FALSE;
        }
        case WM_CLOSE:
            EndDialog(dialog, IDCANCEL);
            return TRUE;
        default:
            return FALSE;
    }
}

// ---------------------------------------------------------------- command line

bool IsElevated() {
    HANDLE token = NULL;
    if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token)) return false;
    TOKEN_ELEVATION elevation = {};
    DWORD size = 0;
    const BOOL ok = GetTokenInformation(token, TokenElevation, &elevation, sizeof(elevation), &size);
    CloseHandle(token);
    return ok && elevation.TokenIsElevated;
}

bool ParseNxArgument(const std::wstring& argument, std::wstring& root) {
    const std::wstring prefix = L"--nx=";
    if (argument.size() <= prefix.size()) return false;
    if (CompareStringOrdinal(argument.c_str(), static_cast<int>(prefix.size()), prefix.c_str(),
                             static_cast<int>(prefix.size()), TRUE) != CSTR_EQUAL) return false;
    root = argument.substr(prefix.size());
    if (root.size() >= 2 && root[0] == L'"' && root[root.size() - 1] == L'"') {
        root = root.substr(1, root.size() - 2);
    }
    return true;
}

int InstallTargets(const std::wstring& only) {
    std::vector<NxInstall> targets;
    if (!only.empty()) {
        NxInstall install;
        install.root = NormalizeRoot(only);
        if (!LooksLikeNx(install.root)) {
            Fail(L"这个目录不像 NX 安装目录：\n" + install.root);
            return 3;
        }
        install.version = VersionOf(install.root);
        targets.push_back(install);
    } else {
        targets = Discover();
    }
    if (targets.empty()) {
        Fail(L"找不到任何 NX 安装。\n\n可以用参数指定，例如：\n"
             L"  NxPartBackupSetup.exe --nx=\"D:\\Program Files\\Siemens\\NX 12.0\"");
        return 3;
    }
    std::wstring text;
    int failed = 0, denied = 0;
    for (size_t i = 0; i < targets.size(); ++i) {
        const Outcome result = InstallInto(targets[i].root);
        if (!result.ok) ++failed;
        if (result.denied) ++denied;
        text += L"【" + targets[i].version + L"】" + targets[i].root + L"\n    " + result.message + L"\n";
    }
    if (denied) text += L"\n有版本因为权限不足失败，请以管理员身份运行。\n";
    text += L"\n以后直接双击 NX 图标启动即可，备份会自动跟着起来。";
    if (failed) Fail(text); else Info(text);
    return failed ? 4 : 0;
}

int UninstallTargets(const std::wstring& only) {
    std::vector<NxInstall> targets;
    if (!only.empty()) {
        NxInstall install;
        install.root = NormalizeRoot(only);
        install.version = VersionOf(install.root);
        targets.push_back(install);
    } else {
        targets = Discover();
    }
    if (targets.empty()) {
        Fail(L"找不到任何 NX 安装，没有可卸载的内容。");
        return 3;
    }
    std::wstring text;
    int changed = 0, failed = 0, denied = 0;
    for (size_t i = 0; i < targets.size(); ++i) {
        const Outcome result = UninstallFrom(targets[i].root);
        if (!result.ok) ++failed;
        if (result.changed) ++changed;
        if (result.denied) ++denied;
        text += L"【" + targets[i].version + L"】" + targets[i].root + L"\n    " + result.message + L"\n";
    }
    if (denied) text += L"\n有版本因为权限不足失败，请以管理员身份运行。\n";
    if (failed) Fail(text);
    else Info(changed ? L"已卸载。\n\n" + text + L"\n备份数据和日志都还在，没有被删除。"
                      : L"没有发现本工具的安装记录，NX 配置未改动。");
    return failed ? 4 : 0;
}

int ReportStatus(const std::wstring& only) {
    std::vector<NxInstall> targets;
    if (!only.empty()) {
        NxInstall install;
        install.root = NormalizeRoot(only);
        install.version = VersionOf(install.root);
        install.installed = InspectInstall(install.root).userStartup;
        targets.push_back(install);
    } else {
        targets = Discover();
    }
    if (targets.empty()) {
        Info(L"没有检测到任何 NX 安装。");
        return 3;
    }
    std::wstring text = L"本机检测到 " + std::to_wstring(targets.size()) + L" 个 NX 安装：\n\n";
    for (size_t i = 0; i < targets.size(); ++i) {
        const Installed state = InspectInstall(targets[i].root);
        text += L"【" + targets[i].version + L"】" + targets[i].root + L"\n";
        text += state.userStartup ? L"    已安装：启动时自动加载\n" : L"    未安装\n";
        if (state.customDirs) text += L"    菜单目录：已加入\n";
    }
    if (!only.empty() && !LooksLikeNx(targets[0].root)) {
        text += L"\n注意：这个目录不像 NX 安装目录（缺少 UGII\\ugii_env.dat 或 NXBIN\\ugraf.exe / UGII\\ugraf.exe）。";
    }
    Info(text);
    return 0;
}

int RunInteractive(HINSTANCE instance) {
    DialogState state;
    state.installs = Discover();
    state.busy = false;
    const INT_PTR result = DialogBoxParamW(instance, MAKEINTRESOURCEW(IDD_INSTALL), NULL, InstallDialogProc,
                                           reinterpret_cast<LPARAM>(&state));
    return result == -1 ? 4 : 0;
}

}  // namespace

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE, LPWSTR, int) {
    int argc = 0;
    LPWSTR* argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    std::vector<std::wstring> args;
    if (argv) {
        for (int i = 1; i < argc; ++i) args.push_back(argv[i]);
        LocalFree(argv);
    }

    bool install = false, uninstall = false, status = false;
    std::wstring root;
    for (size_t i = 0; i < args.size(); ++i) {
        const std::wstring& arg = args[i];
        if (CompareStringOrdinal(arg.c_str(), -1, L"--install", -1, TRUE) == CSTR_EQUAL) install = true;
        else if (CompareStringOrdinal(arg.c_str(), -1, L"--uninstall", -1, TRUE) == CSTR_EQUAL) uninstall = true;
        else if (CompareStringOrdinal(arg.c_str(), -1, L"--status", -1, TRUE) == CSTR_EQUAL) status = true;
        else if (CompareStringOrdinal(arg.c_str(), -1, L"--quiet", -1, TRUE) == CSTR_EQUAL) gQuiet = true;
        else if (ParseNxArgument(arg, root)) { /* value captured */ }
        else {
            Fail(L"不认识的参数：" + arg + L"\n\n"
                 L"用法：\n  NxPartBackupSetup.exe                    打开安装界面\n"
                 L"  NxPartBackupSetup.exe --install          安装到所有检测到的 NX\n"
                 L"  NxPartBackupSetup.exe --nx=\"NX 安装目录\"  只装到指定目录\n"
                 L"  NxPartBackupSetup.exe --uninstall        卸载\n"
                 L"  NxPartBackupSetup.exe --status           只看状态，不改任何东西\n"
                 L"  加 --quiet 不弹窗，结果打印到控制台");
            return 2;
        }
    }
    if ((uninstall && status) || (install && status) || (install && uninstall)) {
        Fail(L"--install、--uninstall、--status 只能选一个。");
        return 2;
    }

    INITCOMMONCONTROLSEX controls = {};
    controls.dwSize = sizeof(controls);
    controls.dwICC = ICC_LISTVIEW_CLASSES | ICC_STANDARD_CLASSES;
    InitCommonControlsEx(&controls);

    if (status) return ReportStatus(root);
    if (uninstall) return UninstallTargets(root);
    if (install || gQuiet) return InstallTargets(root);

    // Double click: show the list of detected NX installations and let the user pick. This is the
    // whole point of being "one install" - the installer has to cope with a machine that has more
    // than one NX, not silently pick one of them.
    if (!IsElevated()) {
        // Writing into "D:\Program Files\..." normally needs elevation. Do not demand it up front:
        // the user may have a writable install, and the dialog itself needs no rights.
        std::vector<NxInstall> installs = Discover();
        bool writable = true;
        for (size_t i = 0; i < installs.size(); ++i) {
            if (!EnvWritable(installs[i].root)) { writable = false; break; }
        }
        if (!installs.empty() && !writable) {
            const std::wstring question =
                L"检测到的 NX 安装目录需要管理员权限才能写入。\n\n是否以管理员身份重新打开安装程序？";
            if (MessageBoxW(NULL, question.c_str(), kTitle, MB_YESNO | MB_ICONQUESTION) == IDYES) {
                wchar_t exe[MAX_PATH * 2] = {};
                GetModuleFileNameW(NULL, exe, MAX_PATH * 2);
                const HINSTANCE launched = ShellExecuteW(NULL, L"runas", exe, L"", ExeDirectory().c_str(), SW_SHOWNORMAL);
                if (reinterpret_cast<INT_PTR>(launched) > 32) return 0;
                Fail(L"无法以管理员身份启动（可能点了「否」）。\n可以右键本程序选「以管理员身份运行」。");
                return 3;
            }
        }
    }
    return RunInteractive(instance);
}
