#include "backup_core.h"
#include <shlobj.h>
#include <algorithm>
#include <cwchar>
#include <sstream>

namespace nxbackup {
namespace {

const DWORD kShare = FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE;
const wchar_t* kSettingsFile = L"settings.ini";
const wchar_t* kStateFile = L"state.ini";
const wchar_t* kLogFile = L"backup.log";

class Handle {
public:
    explicit Handle(HANDLE h) : value_(h) {}
    ~Handle() { Close(); }
    bool Valid() const { return value_ != INVALID_HANDLE_VALUE; }
    HANDLE Get() const { return value_; }
    void Close() { if (Valid()) { CloseHandle(value_); value_ = INVALID_HANDLE_VALUE; } }
private:
    Handle(const Handle&);
    Handle& operator=(const Handle&);
    HANDLE value_;
};

std::wstring Num(unsigned long n) {
    std::wostringstream s;
    s << n;
    return s.str();
}

// Prefix once, never twice: callers pass both plain paths and paths that were already made long,
// and a double prefix ("\\\\?\\\\\\?\\C:...") makes every rename fail.
std::wstring WinPath(const std::wstring& path) {
    if (path.compare(0, 4, L"\\\\?\\") == 0) return path;
    return path.compare(0, 2, L"\\\\") == 0 ? L"\\\\?\\UNC\\" + path.substr(2) : L"\\\\?\\" + path;
}

size_t RootLength(const std::wstring& p) {
    if (p.size() >= 3 && ((p[0] >= L'A' && p[0] <= L'Z') ||
                         (p[0] >= L'a' && p[0] <= L'z')) && p[1] == L':' && p[2] == L'\\')
        return 3;
    if (p.compare(0, 2, L"\\\\") != 0) return 0;
    size_t first = p.find(L'\\', 2);
    if (first == std::wstring::npos || first == 2 || first + 1 == p.size()) return 0;
    size_t second = p.find(L'\\', first + 1);
    if (second == first + 1) return 0;
    return second == std::wstring::npos ? p.size() : second + 1;
}

bool HasInvalidComponent(const std::wstring& p, size_t begin) {
    while (begin < p.size()) {
        size_t end = p.find(L'\\', begin);
        if (end == std::wstring::npos) end = p.size();
        if (end == begin || p[end - 1] == L' ' || p[end - 1] == L'.') return true;
        begin = end + 1;
    }
    return false;
}

DWORD EnsureDirectory(const std::wstring& path) {
    const size_t root = RootLength(path);
    if (!root) return ERROR_BAD_PATHNAME;
    // The drive or UNC share must already exist. A Windows share root need not support GetFileAttributesW.
    for (size_t cursor = root; cursor < path.size(); ) {
        size_t end = path.find(L'\\', cursor);
        if (end == std::wstring::npos) end = path.size();
        const std::wstring current = WinPath(path.substr(0, end));
        if (!CreateDirectoryW(current.c_str(), NULL)) {
            const DWORD error = GetLastError();
            if (error != ERROR_ALREADY_EXISTS && error != ERROR_FILE_EXISTS && error != ERROR_ACCESS_DENIED) return error;
            const DWORD attr = GetFileAttributesW(current.c_str());
            if (attr == INVALID_FILE_ATTRIBUTES) return error;
            if (!(attr & FILE_ATTRIBUTE_DIRECTORY)) return ERROR_DIRECTORY;
        }
        cursor = end + 1;
    }
    return ERROR_SUCCESS;
}

bool WriteAll(HANDLE h, const void* data, size_t size) {
    const char* p = static_cast<const char*>(data);
    while (size) {
        DWORD count = 0;
        if (!WriteFile(h, p, static_cast<DWORD>((std::min)(size, size_t(1024 * 1024))), &count, NULL)) return false;
        if (!count) { SetLastError(ERROR_WRITE_FAULT); return false; }
        p += count;
        size -= count;
    }
    return true;
}

std::string Utf8(const std::wstring& text) {    if (text.empty()) return std::string();
    const int length = static_cast<int>(text.size());
    int size = WideCharToMultiByte(CP_UTF8, 0, text.c_str(), length, NULL, 0, NULL, NULL);
    if (!size) return std::string();
    std::string result(static_cast<size_t>(size), '\0');
    if (!WideCharToMultiByte(CP_UTF8, 0, text.c_str(), length, &result[0], size, NULL, NULL)) return std::string();
    return result;
}

std::wstring Stamp(const SYSTEMTIME& t, bool day) {
    wchar_t s[64];
    if (day) swprintf_s(s, 64, L"%04d-%02d-%02d", t.wYear, t.wMonth, t.wDay);
    else swprintf_s(s, 64, L"%02d%02d%02d-%03d", t.wHour, t.wMinute, t.wSecond, t.wMilliseconds);
    return s;
}

void AppendLog(const std::wstring& directory, const std::wstring& line) {
    if (directory.empty() || EnsureDirectory(directory)) return;
    Handle h(CreateFileW(WinPath(Join(directory, kLogFile)).c_str(), FILE_APPEND_DATA,
                         FILE_SHARE_READ | FILE_SHARE_WRITE, NULL, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL));
    if (!h.Valid()) return;
    SYSTEMTIME t;
    GetLocalTime(&t);
    const std::string text = Utf8(Stamp(t, true) + L" " + Stamp(t, false) + L" pid=" +
                                  Num(GetCurrentProcessId()) + L"  " + line + L"\r\n");
    WriteAll(h.Get(), text.data(), text.size());
}

// Antivirus and indexers briefly hold freshly written files on Windows, which makes an immediate
// rename fail. Retrying a few times turns those transient failures into successes.
bool IsTransientRename(DWORD error) {
    return error == ERROR_SHARING_VIOLATION || error == ERROR_ACCESS_DENIED ||
           error == ERROR_LOCK_VIOLATION || error == ERROR_BUSY;
}

// Removal only ever touches files this tool writes: .prt exports and the manifest. A user who keeps
// notes or drawings in the day folder keeps them, and a non-empty folder simply stays behind.
bool PruneFolderTree(const std::wstring& folder) {
    const std::wstring mask = Join(folder, L"*");
    WIN32_FIND_DATAW child;
    HANDLE listing = FindFirstFileW(WinPath(mask).c_str(), &child);
    if (listing == INVALID_HANDLE_VALUE) return false;
    do {
        if (child.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) continue;
        const std::wstring leaf = child.cFileName;
        const bool ours = _wcsicmp(leaf.c_str(), L"manifest.csv") == 0 ||
                          (leaf.size() > 4 && _wcsicmp(leaf.c_str() + leaf.size() - 4, L".prt") == 0);
        if (ours) DeleteFileW(WinPath(Join(folder, leaf)).c_str());
    } while (FindNextFileW(listing, &child));
    FindClose(listing);
    return RemoveDirectoryW(WinPath(folder).c_str()) != FALSE;
}

DWORD MoveRetry(const std::wstring& source, const std::wstring& target, DWORD flags) {
    DWORD error = ERROR_SUCCESS;
    for (int attempt = 0; attempt < 5; ++attempt) {
        if (MoveFileExW(source.c_str(), target.c_str(), flags)) return ERROR_SUCCESS;
        error = GetLastError();
        if (!IsTransientRename(error)) return error;
        Sleep(100);
    }
    return error;
}

std::wstring Field(const std::wstring& value) {
    std::wstring s(L"\"");
    if (!value.empty() && value.find_first_of(L"=+-@\t\r\n") == 0) s += L"'";
    for (size_t i = 0; i < value.size(); ++i) {
        if (value[i] == L'\"') s += L'\"';
        s += value[i];
    }
    return s + L"\"";
}

const wchar_t* StatusName(EntryStatus status) {
    switch (status) {
    case Exported: return L"EXPORTED";
    case ExportedNoStructure: return L"EXPORTED_ASSEMBLY_NO_STRUCTURE";
    case Reused: return L"REUSED";
    case AssemblySkipped: return L"ASSEMBLY_NO_GEOMETRY";
    case NoGeometry: return L"NO_GEOMETRY";
    case DuplicateName: return L"DUPLICATE_NAME";
    default: return L"EXPORT_FAILED";
    }
}

DWORD WriteReport(const std::wstring& path, const std::wstring& report) {    const std::string bytes = "\xef\xbb\xbf" + Utf8(report);
    Handle h(CreateFileW(WinPath(path).c_str(), GENERIC_WRITE, 0, NULL, CREATE_NEW,
                         FILE_ATTRIBUTE_NORMAL, NULL));
    if (!h.Valid()) return GetLastError();
    if (!WriteAll(h.Get(), bytes.data(), bytes.size()) || !FlushFileBuffers(h.Get())) return GetLastError();
    return ERROR_SUCCESS;
}

std::wstring ManifestText(const std::vector<Entry>& entries) {
    std::wstring csv = L"status,source,backup_file,objects,hidden_objects,elapsed_ms,unsaved_edits,assembly,warning,error\r\n";
    for (size_t i = 0; i < entries.size(); ++i) {
        const Entry& e = entries[i];
        csv += Field(StatusName(e.status)) + L"," + Field(e.source) + L"," + Field(e.file) + L"," +
               Num(e.objects) + L"," + Num(e.hidden) + L"," +
               Num(static_cast<unsigned long>(e.elapsedMs)) + L"," +
               (e.dirty ? L"yes" : L"no") + L"," + (e.assembly ? L"yes" : L"no") + L"," +
               (e.warning ? Num(static_cast<unsigned long>(e.warning)) : std::wstring()) + L"," +
               Field(e.note) + L"\r\n";
    }
    return csv;
}

// Reads a whole UTF-16LE file with BOM into text; returns the raw Win32 error.
DWORD ReadText(const std::wstring& path, std::wstring& text) {
    Handle h(CreateFileW(WinPath(path).c_str(), GENERIC_READ, kShare, NULL, OPEN_EXISTING,
                         FILE_ATTRIBUTE_NORMAL, NULL));
    if (!h.Valid()) {
        const DWORD error = GetLastError();
        return error == ERROR_PATH_NOT_FOUND || error == ERROR_FILE_NOT_FOUND ? ERROR_FILE_NOT_FOUND : error;
    }
    LARGE_INTEGER size;
    if (!GetFileSizeEx(h.Get(), &size)) return GetLastError();
    if (size.QuadPart < 2 || size.QuadPart > 262144 || size.QuadPart % sizeof(wchar_t)) return ERROR_INVALID_DATA;
    std::vector<wchar_t> data(static_cast<size_t>(size.QuadPart / sizeof(wchar_t)));
    DWORD read = 0;
    if (!ReadFile(h.Get(), &data[0], static_cast<DWORD>(size.QuadPart), &read, NULL)) return GetLastError();
    if (read != size.QuadPart || data[0] != 0xfeff) return ERROR_INVALID_DATA;
    text.assign(data.begin() + 1, data.end());
    return ERROR_SUCCESS;
}

DWORD WriteText(const std::wstring& path, const std::wstring& text) {
    Handle h(CreateFileW(path.c_str(), GENERIC_WRITE, 0, NULL, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, NULL));
    if (!h.Valid()) return GetLastError();
    const std::wstring body = std::wstring(L"\xfeff") + text;
    if (!WriteAll(h.Get(), body.data(), body.size() * sizeof(wchar_t)) || !FlushFileBuffers(h.Get()))
        return GetLastError();
    return ERROR_SUCCESS;
}

DWORD ReplaceFile(const std::wstring& directory, const wchar_t* name, const std::wstring& text) {
    const DWORD dirError = EnsureDirectory(directory);
    if (dirError) return dirError;
    const std::wstring tmp = WinPath(Join(directory, std::wstring(L"tmp-") + Num(GetCurrentProcessId()) +
                                                   L"-" + Num(GetTickCount()) + L"-" + name));
    const std::wstring finalPath = WinPath(Join(directory, name));
    DWORD error = WriteText(tmp, text);
    if (!error && !MoveFileExW(tmp.c_str(), finalPath.c_str(), MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH))
        error = GetLastError();
    if (error) DeleteFileW(tmp.c_str());
    return error;
}

}  // namespace

void LogEvent(const std::wstring& directory, const std::wstring& line) noexcept {
    try { AppendLog(directory, line); } catch (...) {}
}

std::wstring Join(const std::wstring& base, const std::wstring& name) {
    if (base.empty()) return name;
    return (base[base.size() - 1] == L'\\' ? base : base + L'\\') + name;
}

bool AbsolutePath(const std::wstring& text, std::wstring& path) {
    if (text.empty() || text.size() >= 32760) return false;
    std::wstring input(text);
    std::replace(input.begin(), input.end(), L'/', L'\\');
    if (input.compare(0, 8, L"\\\\?\\UNC\\") == 0) input = L"\\\\" + input.substr(8);
    else if (input.compare(0, 4, L"\\\\?\\") == 0 && input.size() > 6 && input[5] == L':') input.erase(0, 4);
    const size_t root = RootLength(input);
    if (!root || input.compare(0, 4, L"\\\\.\\") == 0 || input.compare(0, 4, L"\\\\?\\") == 0) return false;
    for (size_t i = 0; i < input.size(); ++i) {
        wchar_t c = input[i];
        if (c < 32 || wcschr(L"*?\"<>|", c) || (c == L':' && !(root == 3 && i == 1))) return false;
    }
    DWORD n = GetFullPathNameW(input.c_str(), 0, NULL, NULL);
    if (!n || n >= 32760) return false;
    std::vector<wchar_t> buf(n);
    n = GetFullPathNameW(input.c_str(), n, &buf[0], NULL);
    if (!n || n >= buf.size()) return false;
    std::wstring normalized(&buf[0], n);
    normalized.erase(std::unique(normalized.begin() + 1, normalized.end(),
        [](wchar_t a, wchar_t b) { return a == L'\\' && b == L'\\'; }), normalized.end());
    const bool unc = normalized.compare(0, 2, L"\\\\") == 0;
    const size_t normalizedRoot = RootLength(normalized);
    if (!normalizedRoot || HasInvalidComponent(normalized, unc ? 2 : normalizedRoot)) return false;
    while (normalized.size() > (unc ? normalizedRoot - (normalized[normalizedRoot - 1] == L'\\' ? 1 : 0) : 3) &&
           normalized[normalized.size() - 1] == L'\\') normalized.erase(normalized.size() - 1);
    path.swap(normalized);
    return true;
}

bool IsNativePart(const std::wstring& path) {
    return path.size() > 4 && _wcsicmp(path.c_str() + path.size() - 4, L".prt") == 0;
}

std::wstring FileStem(const std::wstring& path) {
    const size_t slash = path.find_last_of(L'\\');
    const std::wstring leaf = slash == std::wstring::npos ? path : path.substr(slash + 1);
    const size_t dot = leaf.find_last_of(L'.');
    return dot == std::wstring::npos ? leaf : leaf.substr(0, dot);
}

bool ParseMinutes(const std::wstring& text, unsigned& minutes) {
    if (text.empty() || text.size() > 4) return false;
    unsigned value = 0;
    for (size_t i = 0; i < text.size(); ++i) {
        if (text[i] < L'0' || text[i] > L'9') return false;
        value = value * 10 + static_cast<unsigned>(text[i] - L'0');
    }
    if (!value || value > kMaxMinutes) return false;
    minutes = value;
    return true;
}

bool ParseKeepDays(const std::wstring& text, unsigned& days) {
    if (text.empty() || text.size() > 4) return false;
    unsigned value = 0;
    for (size_t i = 0; i < text.size(); ++i) {
        if (text[i] < L'0' || text[i] > L'9') return false;
        value = value * 10 + static_cast<unsigned>(text[i] - L'0');
    }
    if (!value || value > kMaxKeepDays) return false;
    days = value;
    return true;
}

std::wstring SettingsDirectory() {
    const DWORD needed = GetEnvironmentVariableW(L"NXPARTBACKUP_CONFIG_DIR", NULL, 0);
    if (needed > 1 && needed < 32760) {
        std::vector<wchar_t> custom(needed);
        const DWORD size = GetEnvironmentVariableW(L"NXPARTBACKUP_CONFIG_DIR", &custom[0], needed);
        std::wstring normalized;
        if (size && size < needed && AbsolutePath(&custom[0], normalized)) return normalized;
        return std::wstring();
    }
    wchar_t p[MAX_PATH] = {};
    if (FAILED(SHGetFolderPathW(NULL, CSIDL_LOCAL_APPDATA, NULL, SHGFP_TYPE_CURRENT, p))) return std::wstring();
    return Join(p, L"NxPartBackup");
}

DWORD LoadSettings(const std::wstring& directory, Settings& settings) {
    settings = Settings();
    if (directory.empty()) return ERROR_PATH_NOT_FOUND;
    std::wstring text;
    const DWORD read = ReadText(Join(directory, kSettingsFile), text);
    if (read == ERROR_FILE_NOT_FOUND) return ERROR_SUCCESS;
    if (read) return read;
    std::wistringstream values(text);
    Settings parsed;
    bool enabledSeen = false, minutesSeen = false, rootSeen = false;
    std::wstring line;
    while (std::getline(values, line)) {
        if (!line.empty() && line[line.size() - 1] == L'\r') line.erase(line.size() - 1);
        if (line.empty() || line == L"[NXBackup]") continue;
        if (line == L"Enabled=0" || line == L"Enabled=1") {
            if (enabledSeen) return ERROR_INVALID_DATA;
            parsed.enabled = line == L"Enabled=1";
            enabledSeen = true;
        } else if (line.compare(0, 8, L"Minutes=") == 0) {
            if (minutesSeen || !ParseMinutes(line.substr(8), parsed.minutes)) return ERROR_INVALID_DATA;
            minutesSeen = true;
        } else if (line.compare(0, 5, L"Root=") == 0) {
            if (rootSeen || (line.size() > 5 && !AbsolutePath(line.substr(5), parsed.root))) return ERROR_INVALID_DATA;
            rootSeen = true;
        } else if (line.compare(0, 9, L"KeepDays=") == 0) {
            // Absent in 2.0 settings files: those keep the default five days.
            if (!ParseKeepDays(line.substr(9), parsed.keepDays)) return ERROR_INVALID_DATA;
        } else if (line.compare(0, 5, L"Save=") == 0) {
            // v1.x wrote "Save=" to remember whether it saved before copying. v2 never saves; accept and ignore.
        } else return ERROR_INVALID_DATA;
    }
    if (!enabledSeen || !minutesSeen || !rootSeen || (parsed.enabled && parsed.root.empty())) return ERROR_INVALID_DATA;
    settings = parsed;
    return ERROR_SUCCESS;
}

DWORD SaveSettings(const std::wstring& directory, const Settings& settings) {
    std::wstring root;
    if (settings.minutes == 0 || settings.minutes > kMaxMinutes || settings.keepDays == 0 ||
        settings.keepDays > kMaxKeepDays ||
        (settings.root.empty() ? settings.enabled : !AbsolutePath(settings.root, root))) return ERROR_INVALID_PARAMETER;
    const std::wstring content = std::wstring(L"[NXBackup]\r\nEnabled=") + (settings.enabled ? L"1" : L"0") +
                                 L"\r\nMinutes=" + Num(settings.minutes) +
                                 L"\r\nKeepDays=" + Num(settings.keepDays) + L"\r\nRoot=" + root + L"\r\n";
    return ReplaceFile(directory, kSettingsFile, content);
}

std::wstring ResultText(const Result& r) {
    if (r.state == Ready) return L"尚未备份";
    if (r.state == NoParts) return L"当前会话没有已加载的图档";
    if (r.state == Cancelled) return L"备份已取消";
    if (r.state == ManagedMode) return L"Teamcenter 管理模式不在备份范围内";
    if (r.state == NxQueryFailed) return L"无法读取 NX 会话（NX 错误 " + Num(r.error) + L"）";
    if (r.state == Unchanged) return L"图档与上一批次相同，本轮回已跳过";
    std::wstring s = r.state == Completed ? L"备份完成" : r.state == Partial ? L"备份部分完成" : L"备份失败";
    s += L"：导出 " + Num(r.exported);
    if (r.reused) s += L"，沿用 " + Num(r.reused);
    s += L"，跳过 " + Num(r.skipped) + L"，失败 " + Num(r.failed);
    if (r.dirty) s += L"（含未保存修改 " + Num(r.dirty) + L" 个）";
    s += L"。";
    if (r.prunedDays) s += L"已清理过期备份 " + Num(r.prunedDays) + L" 天。";
    if (r.error) s += L" Windows 错误 " + Num(r.error) + L"。";
    return s;
}

std::wstring BatchStatusText(const Batch& batch) {
    if (!batch.active) return std::wstring();
    // Progress counts only the parts that really need an export: the ones carried forward are
    // already done and would otherwise make the count jump or stall at a number that never moves.
    if (batch.index < batch.todo.size()) {
        const size_t slot = batch.todo[batch.index];
        std::wstring name = slot < batch.parts.size() ? FileStem(batch.parts[slot].source) : std::wstring();
        if (name.empty()) name = L"未命名图档";
        const ULONGLONG waiting = batch.started ? (GetTickCount64() - batch.started) / 1000 : 0;
        std::wstring text = L"正在导出 " + Num(static_cast<unsigned long>(batch.index + 1)) + L"/" +
                            Num(static_cast<unsigned long>(batch.todo.size())) + L"：" + name;
        if (waiting >= 3) text += L"（已用 " + Num(static_cast<unsigned long>(waiting)) + L" 秒）";
        return text;
    }
    return L"正在写入清单并发布批次…";
}

std::wstring BackupFileFor(const Part& part, const std::vector<std::wstring>& taken) {
    std::wstring stem = FileStem(part.source);
    if (stem.empty()) stem = L"未命名";
    // Keep the final path well below MAX_PATH: NX writes the export through its own file layer.
    if (stem.size() > 80) stem.erase(80);
    while (!stem.empty() && (stem[stem.size() - 1] == L' ' || stem[stem.size() - 1] == L'.')) stem.erase(stem.size() - 1);
    for (size_t i = 0; i < stem.size(); ++i) if (wcschr(L"\\/:*?\"<>|", stem[i])) stem[i] = L'_';
    if (stem.empty()) stem = L"未命名";
    // Files sit directly in the dated folder: one glance shows every part of that day.
    for (unsigned n = 1; n <= 500; ++n) {
        const std::wstring candidate = stem + L"_bak" + (n == 1 ? L"" : L"-" + Num(n)) + L".prt";
        bool used = false;
        for (size_t i = 0; i < taken.size() && !used; ++i)
            used = _wcsicmp(taken[i].c_str(), candidate.c_str()) == 0;
        if (!used) return candidate;
    }
    return std::wstring();
}

std::wstring TempExportFor(const std::wstring& file, unsigned attempt) {
    std::wstring stem = file;
    if (stem.size() > 4 && _wcsicmp(stem.c_str() + stem.size() - 4, L".prt") == 0) stem.erase(stem.size() - 4);
    return stem + L"~tmp" + (attempt > 1 ? L"-" + Num(attempt) : std::wstring()) + L".prt";
}

bool PublishExport(const std::wstring& temp, const std::wstring& final, std::wstring& keptTemp) {
    keptTemp.clear();
    const DWORD error = MoveRetry(WinPath(temp), WinPath(final),
                                 MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH);
    if (!error) return true;
    keptTemp = temp;
    return false;
}

void ClearStaleTemps(const std::wstring& folder) {
    WIN32_FIND_DATAW data;
    Handle find(FindFirstFileW(WinPath(Join(folder, L"*~tmp*.prt")).c_str(), &data));
    if (!find.Valid()) return;
    do {
        if (data.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) continue;
        DeleteFileW(WinPath(Join(folder, data.cFileName)).c_str());
    } while (FindNextFileW(find.Get(), &data));
}

std::wstring EntryStatusText(const Entry& entry) {
    std::wstring text(StatusName(entry.status));
    if (entry.objects) text += L"（" + Num(entry.objects) + L" 个对象";
    if (entry.objects && entry.hidden) text += L"，其中 " + Num(entry.hidden) + L" 个隐藏或在关闭的图层上";
    if (entry.objects) text += L"）";
    return text;
}

// Carrying a part forward: the part on disk is byte for byte what the last round exported, so that
// export is still the right backup. A hard link makes the new folder hold the same bytes without
// writing anything, which is what keeps an unchanged part from costing an export at all.
bool CarryForward(const std::wstring& previousFolder, const std::wstring& previousFile,
                  const std::wstring& folder, const std::wstring& file, std::wstring& note) {
    note.clear();
    if (previousFolder.empty() || previousFile.empty() || file.empty() || folder.empty()) {
        note = L"没有可沿用的上一版备份";
        return false;
    }
    const std::wstring source = WinPath(Join(previousFolder, previousFile));
    if (GetFileAttributesW(source.c_str()) == INVALID_FILE_ATTRIBUTES) {
        // The earlier folder is gone (retention removed it, someone cleared it) or the file was
        // renamed. Exporting again is the right answer, so this is not an error to report as one.
        note = L"上一版备份已不存在，改为重新导出";
        return false;
    }
    const std::wstring target = WinPath(Join(folder, file));
    if (_wcsicmp(source.c_str(), target.c_str()) == 0) {
        // Same day and same name: the folder already holds this part's only backup, nothing to add.
        return true;
    }
    DeleteFileW(target.c_str());
    // Volumes without hard link support (FAT32, exFAT) or a backup root on another drive fall back
    // to a copy; that still costs far less than re-running the export.
    if (CreateHardLinkW(target.c_str(), source.c_str(), NULL)) return true;
    if (CopyFileW(source.c_str(), target.c_str(), FALSE)) return true;
    const DWORD error = GetLastError();
    DeleteFileW(target.c_str());
    note = L"无法沿用上一版备份（Windows 错误 " + Num(error) + L"）";
    return false;
}

DWORD PrepareBatch(const std::wstring& root, std::wstring& folder) {
    folder.clear();
    std::wstring normalized;
    if (!AbsolutePath(root, normalized)) return ERROR_BAD_PATHNAME;
    SYSTEMTIME now;
    GetLocalTime(&now);
    const std::wstring day = Join(normalized, Stamp(now, true));
    const DWORD error = EnsureDirectory(day);
    if (error) return error;
    folder = day;
    return ERROR_SUCCESS;
}

DWORD CommitBatch(const std::wstring& folder, const std::vector<Entry>& entries, Result& result) {
    result.exported = result.skipped = result.failed = result.dirty = 0;
    if (folder.empty()) { result.state = Failed; result.error = ERROR_BAD_PATHNAME; return result.error; }
    // Every round rewrites the same manifest: the folder describes the newest state only.
    const std::wstring manifest = Join(folder, L"manifest.csv");
    const std::wstring tmp = Join(folder, L"manifest~tmp.csv");
    DeleteFileW(WinPath(tmp).c_str());
    DWORD error = WriteReport(tmp, ManifestText(entries));
    if (!error) {
        result.error = MoveRetry(WinPath(tmp), WinPath(manifest), MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH);
        error = result.error;
    }
    if (error) DeleteFileW(WinPath(tmp).c_str());
    result.folder = folder;
    for (size_t i = 0; i < entries.size(); ++i) {
        const Entry& e = entries[i];
        if (e.status == Exported || e.status == ExportedNoStructure) ++result.exported;
        else if (e.status == Reused) ++result.reused;
        else if (e.status == ExportFailed) ++result.failed;
        else ++result.skipped;
        if (e.dirty && (e.status == Exported || e.status == ExportedNoStructure)) ++result.dirty;
    }
    if (error) {
        result.state = Failed;
        return error;
    }
    result.stamp = GetTickCount64();
    // A round that only carried files forward is not "partial": nothing was left out. It is only
    // partial when a part was skipped or failed.
    result.state = result.failed && !result.exported && !result.reused ? Failed
                 : (result.skipped || result.failed) ? Partial : Completed;
    return ERROR_SUCCESS;
}

// A dated folder is named after its own day, so the name is the truth: copying a backup tree or
// deleting a file inside an old folder must not make it look fresh again.
bool DatedFolder(const std::wstring& name, FILETIME& stamp) {
    if (name.size() != 10 || name[4] != L'-' || name[7] != L'-') return false;
    unsigned digits[8] = {};
    size_t n = 0;
    for (size_t i = 0; i < name.size(); ++i) {
        if (i == 4 || i == 7) continue;
        if (name[i] < L'0' || name[i] > L'9') return false;
        digits[n++] = static_cast<unsigned>(name[i] - L'0');
    }
    const unsigned year = digits[0] * 1000 + digits[1] * 100 + digits[2] * 10 + digits[3];
    const unsigned month = digits[4] * 10 + digits[5];
    const unsigned day = digits[6] * 10 + digits[7];
    if (year < 1980 || !month || month > 12 || !day || day > 31) return false;
    SYSTEMTIME when = {};
    when.wYear = static_cast<WORD>(year);
    when.wMonth = static_cast<WORD>(month);
    when.wDay = static_cast<WORD>(day);
    return SystemTimeToFileTime(&when, &stamp) != 0;
}

DWORD PruneFolders(const std::wstring& root, unsigned keepDays, unsigned& removed) {
    removed = 0;
    if (!keepDays || keepDays > kMaxKeepDays) return ERROR_INVALID_PARAMETER;
    std::wstring normalized;
    if (!AbsolutePath(root, normalized)) return ERROR_BAD_PATHNAME;
    const std::wstring pattern = Join(normalized, L"*");
    WIN32_FIND_DATAW data;
    Handle find(FindFirstFileW(WinPath(pattern).c_str(), &data));
    if (!find.Valid()) {
        const DWORD error = GetLastError();
        return error == ERROR_FILE_NOT_FOUND ? ERROR_SUCCESS : error;
    }
    SYSTEMTIME today;
    GetLocalTime(&today);
    today.wHour = today.wMinute = today.wSecond = today.wMilliseconds = 0;
    FILETIME todayFile;
    if (!SystemTimeToFileTime(&today, &todayFile)) return ERROR_INVALID_DATA;
    ULARGE_INTEGER nowTicks;
    nowTicks.LowPart = todayFile.dwLowDateTime;
    nowTicks.HighPart = todayFile.dwHighDateTime;
    // Only folders named exactly YYYY-MM-DD are ours; anything else in the root is left alone.
    const ULONGLONG keepTicks = static_cast<ULONGLONG>(keepDays) * 24ULL * 60ULL * 60ULL * 10000000ULL;
    std::vector<std::wstring> stale;
    do {
        if (!(data.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY)) continue;
        const std::wstring name = data.cFileName;
        FILETIME dayFile;
        if (!DatedFolder(name, dayFile)) continue;
        ULARGE_INTEGER when;
        when.LowPart = dayFile.dwLowDateTime;
        when.HighPart = dayFile.dwHighDateTime;
        if (when.QuadPart >= nowTicks.QuadPart) continue;             // Today or later.
        if (nowTicks.QuadPart - when.QuadPart < keepTicks) continue;  // Still inside the window.
        stale.push_back(Join(normalized, name));
    } while (FindNextFileW(find.Get(), &data));
    find.Close();
    for (size_t i = 0; i < stale.size(); ++i)
        if (PruneFolderTree(stale[i])) ++removed;
    return ERROR_SUCCESS;
}

bool Fingerprint(const Part& part, std::wstring& text) {
    text.clear();
    if (part.queryError || part.unsaved || part.source.empty()) return false;
    WIN32_FILE_ATTRIBUTE_DATA info = {};
    if (!GetFileAttributesExW(WinPath(part.source).c_str(), GetFileExInfoStandard, &info)) return false;
    if (info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) return false;
    text = (part.dirty ? L"1|" : L"0|") +
           Num(info.ftLastWriteTime.dwHighDateTime) + L"_" + Num(info.ftLastWriteTime.dwLowDateTime) + L"|" +
           Num(info.nFileSizeHigh) + L"_" + Num(info.nFileSizeLow);
    return true;
}

bool SameAsLastBatch(const std::vector<Part>& parts, const LastState& last) {
    if (parts.empty() || last.folder.empty() || last.parts.empty()) return false;
    for (size_t i = 0; i < parts.size(); ++i) {
        if (parts[i].dirty) return false;  // Unsaved edits never compare equal: always export.
        std::wstring current;
        if (!Fingerprint(parts[i], current)) return false;
        bool matched = false;
        for (size_t k = 0; k < last.parts.size() && !matched; ++k) {
            if (_wcsicmp(last.parts[k].source.c_str(), parts[i].source.c_str()) != 0) continue;
            matched = last.parts[k].fingerprint == current;
            break;
        }
        if (!matched) return false;
    }
    return true;
}

bool Carryable(const Part& part, const LastState& last, PartState& archived) {
    archived = PartState();
    // Unsaved edits are the whole point of exporting: a part with them never carries forward, no
    // matter how old its file on disk is.
    if (part.dirty || part.unsaved || part.queryError || part.source.empty()) return false;
    if (last.folder.empty() || last.parts.empty()) return false;
    std::wstring current;
    if (!Fingerprint(part, current)) return false;
    for (size_t i = 0; i < last.parts.size(); ++i) {
        if (_wcsicmp(last.parts[i].source.c_str(), part.source.c_str()) != 0) continue;
        // The file must be the exact one that was archived, and that archive must still exist.
        if (last.parts[i].fingerprint != current || last.parts[i].file.empty()) return false;
        archived = last.parts[i];
        return true;
    }
    return false;
}

DWORD LoadState(const std::wstring& directory, LastState& state) {
    state = LastState();
    if (directory.empty()) return ERROR_PATH_NOT_FOUND;
    std::wstring text;
    const DWORD read = ReadText(Join(directory, kStateFile), text);
    if (read == ERROR_FILE_NOT_FOUND) return ERROR_SUCCESS;
    if (read) return read;
    std::wistringstream values(text);
    std::wstring line;
    while (std::getline(values, line)) {
        if (!line.empty() && line[line.size() - 1] == L'\r') line.erase(line.size() - 1);
        if (line.empty() || line == L"[State]") continue;
        if (line.compare(0, 7, L"Folder=") == 0) state.folder = line.substr(7);
        else if (line.compare(0, 5, L"Part=") == 0) {
            // Part=<fingerprint>\t<source>\t<file>\t<objects>\t<hidden>
            // Files written by 3.2 and earlier stop after <source>; those parts simply have no
            // recorded file name yet, so their first 3.3 round exports them once and fills it in.
            const std::wstring body = line.substr(5);
            std::vector<std::wstring> fields;
            size_t begin = 0;
            for (;;) {
                const size_t tab = body.find(L'\t', begin);
                fields.push_back(body.substr(begin, tab == std::wstring::npos ? tab : tab - begin));
                if (tab == std::wstring::npos) break;
                begin = tab + 1;
            }
            if (fields.size() < 2 || fields[0].empty() || fields[1].empty()) continue;
            PartState item;
            item.fingerprint = fields[0];
            item.source = fields[1];
            if (fields.size() >= 3) item.file = fields[2];
            if (fields.size() >= 5) {
                item.objects = static_cast<unsigned>(_wtoi(fields[3].c_str()));
                item.hidden = static_cast<unsigned>(_wtoi(fields[4].c_str()));
            }
            state.parts.push_back(item);
        }
    }
    return ERROR_SUCCESS;
}

DWORD SaveState(const std::wstring& directory, LastState& state,
                const std::vector<Part>& parts, const std::vector<Entry>& entries) {
    if (directory.empty()) return ERROR_PATH_NOT_FOUND;
    state.parts.clear();
    std::wstring text = L"[State]\r\nFolder=" + state.folder + L"\r\n";
    for (size_t i = 0; i < parts.size(); ++i) {
        std::wstring fingerprint;
        // Parts NX cannot fingerprint (never saved, unreadable path) are not recorded: there is
        // nothing to compare next round, so they are exported every time by definition.
        if (!Fingerprint(parts[i], fingerprint)) continue;
        const Entry* entry = i < entries.size() ? &entries[i] : NULL;
        PartState item;
        item.source = parts[i].source;
        item.fingerprint = fingerprint;
        // Only a part that really has a file in the round may be carried forward later. A part that
        // failed or held no geometry is still recorded, with no file, so an idle session can still
        // be recognised as unchanged and skipped without re-walking every part.
        if (entry && (entry->status == Exported || entry->status == ExportedNoStructure ||
                      entry->status == Reused) && !entry->file.empty()) {
            item.file = entry->file;
            item.objects = entry->objects;
            item.hidden = entry->hidden;
        }
        state.parts.push_back(item);
        text += L"Part=" + item.fingerprint + L"\t" + item.source + L"\t" + item.file + L"\t" +
                Num(item.objects) + L"\t" + Num(item.hidden) + L"\r\n";
    }
    return ReplaceFile(directory, kStateFile, text);
}

}  // namespace nxbackup
