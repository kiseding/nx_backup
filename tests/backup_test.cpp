// Standalone Windows test. WNT_STATIC_LINK replaces NX imports with the test stubs below.
#include "../src/nx_part_backup.cpp"
#include <cstring>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <iterator>
#include <stdexcept>

namespace {
using namespace nxbackup;

struct FakePart {
    std::string path;
    bool dirty;
    bool assembly;
    bool empty;
    bool failExport;
    int failCode;
};

std::vector<FakePart> fakeParts;
DWORD uiThread = 0;
HWND fakeParent = NULL;
bool ufInitialized = false, fakeBusy = false, fakeManaged = false, fakeDisplay = true;
bool fakePartial = false;
// When set, the second object of every part answers UF_OBJ_DELETED, the way a dead tag left behind
// by a deleted body does. It must be dropped from the export list instead of failing the part.
bool fakeDeadTag = false;
unsigned lockChecks = 0, queryCount = 0, initCount = 0, terminateCount = 0, exportCalls = 0;
std::vector<std::wstring> exportTargets;
const char kUnsavedMarker[] = "\nUNSAVED-IN-MEMORY-EDIT";
const int kErrorFileExists = 640004;

void Check(bool ok, const char* message) {
    if (!ok) throw std::runtime_error(message);
}
void CheckUi() { Check(GetCurrentThreadId() == uiThread, "UF API called off the GUI thread"); }

void NewDirectory(const std::wstring& directory) {
    Check(CreateDirectoryW(directory.c_str(), NULL) != 0, "could not create fixture directory");
}
void WriteFixture(const std::wstring& path, const std::string& data) {
    HANDLE h = CreateFileW(path.c_str(), GENERIC_WRITE, 0, NULL, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, NULL);
    Check(h != INVALID_HANDLE_VALUE, "could not create fixture file");
    DWORD size = static_cast<DWORD>(data.size()), written = 0;
    BOOL ok = !size || WriteFile(h, data.data(), size, &written, NULL);
    CloseHandle(h);
    Check(ok && written == size, "could not write fixture file");
}
std::string Ansi(const std::wstring& s) {
    const int n = WideCharToMultiByte(CP_ACP, 0, s.c_str(), -1, NULL, 0, NULL, NULL);
    Check(n > 0, "path cannot be encoded for the mock UF API");
    std::string out(static_cast<size_t>(n), '\0');
    Check(WideCharToMultiByte(CP_ACP, 0, s.c_str(), -1, &out[0], n, NULL, NULL) != 0, "encoding failed");
    out.resize(static_cast<size_t>(n - 1));
    return out;
}
std::wstring Wide(const std::string& s) {
    const int n = MultiByteToWideChar(CP_ACP, 0, s.c_str(), -1, NULL, 0);
    if (n <= 1) return std::wstring();
    std::vector<wchar_t> out(static_cast<size_t>(n));
    MultiByteToWideChar(CP_ACP, 0, s.c_str(), -1, &out[0], n);
    return std::wstring(&out[0], static_cast<size_t>(n - 1));
}

std::string Bytes(const std::wstring& path) {
    std::ifstream in(path.c_str(), std::ios::binary);
    if (!in.good()) {
        std::string why = "could not read: ";
        why += Ansi(path);
        throw std::runtime_error(why);
    }
    return std::string(std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>());
}
unsigned PrtCount(const std::wstring& directory) {
    WIN32_FIND_DATAW data;
    HANDLE find = FindFirstFileW(Join(directory, L"*.prt").c_str(), &data);
    if (find == INVALID_HANDLE_VALUE) return 0;
    unsigned count = 0;
    do {
        if (!(data.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY)) ++count;
    } while (FindNextFileW(find, &data));
    FindClose(find);
    return count;
}
std::wstring DriveRelative(const std::wstring& path) {
    Check(path.size() > 3 && path[1] == L':', "tests require a drive-letter workspace");
    const wchar_t drive = path[0] >= L'a' && path[0] <= L'z' ? path[0] - L'a' + L'A' : path[0];
    return L"drive-" + std::wstring(1, drive) + L"\\" + path.substr(3);
}
Part Item(const std::wstring& path, bool dirty = false) {
    Part part;
    part.source = path;
    part.dirty = dirty;
    part.tag = 1;
    return part;
}
template <typename Predicate>
bool PumpUntil(Predicate ready, DWORD milliseconds, bool ignoreWindowTimers = false) {
    const ULONGLONG until = GetTickCount64() + milliseconds;
    for (;;) {
        MSG msg;
        while (PeekMessageW(&msg, NULL, 0, 0, PM_REMOVE)) {
            Check(msg.message != WM_QUIT, "unexpected quit during timer test");
            if (ignoreWindowTimers && msg.message == WM_TIMER) continue;
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
        if (ready()) return true;
        const ULONGLONG now = GetTickCount64();
        if (now >= until) return false;
        Check(MsgWaitForMultipleObjectsEx(0, NULL, static_cast<DWORD>(until - now), QS_ALLINPUT,
                                          MWMO_INPUTAVAILABLE) != WAIT_FAILED, "message wait failed");
    }
}

// Runs one whole batch on the current thread, one pulse at a time.
void RunBatch(const char* what) {
    const ULONGLONG until = GetTickCount64() + 30000;
    for (;;) {
        if (!g->batch.active) break;
        AdvanceBatch();
        MSG msg;
        while (PeekMessageW(&msg, NULL, 0, 0, PM_REMOVE)) {
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
        Check(GetTickCount64() < until, what);
    }
}

void CoreTests(const std::wstring& root, const std::wstring& first, const std::wstring& second) {
    unsigned n = 0;
    Check(ParseMinutes(L"1", n) && n == 1, "minimum interval");
    Check(ParseMinutes(L"1440", n) && n == 1440, "maximum interval");
    Check(!ParseMinutes(L"0", n) && !ParseMinutes(L"1441", n) && !ParseMinutes(L"1e2", n), "reject invalid intervals");
    Check(ParseKeepDays(L"1", n) && n == 1 && ParseKeepDays(L"3650", n) && n == 3650, "retention range");
    Check(!ParseKeepDays(L"0", n) && !ParseKeepDays(L"3651", n) && !ParseKeepDays(L"", n), "reject invalid retention");
    std::wstring path;
    Check(!AbsolutePath(L"a.prt", path) && !AbsolutePath(L"C:relative", path) &&
          !AbsolutePath(L"C:\\bad|name", path) && !AbsolutePath(L"C:\\foo:stream", path), "reject invalid paths");
    Check(AbsolutePath(L"\\\\server\\share\\backup\\", path) && path == L"\\\\server\\share\\backup", "UNC path normalization");
    Check(AbsolutePath(L"C:/NX//native/../backup/", path) && path == L"C:\\NX\\backup", "local path normalization");

    const std::wstring config = Join(root, L"测试配置");
    Settings initial;
    Check(!LoadSettings(config, initial) && !initial.enabled && initial.minutes == 15 &&
          initial.keepDays == kDefaultKeepDays && initial.root.empty(), "defaults on first run");
    Settings configSaved;
    configSaved.enabled = true;
    configSaved.minutes = 7;
    configSaved.keepDays = 3;
    configSaved.root = Join(root, L"归档测试");
    Check(!SaveSettings(config, configSaved) && !LoadSettings(config, initial) &&
          initial.enabled && initial.minutes == 7 && initial.keepDays == 3 &&
          initial.root == configSaved.root, "Unicode settings round trip");
    Settings updated = configSaved;
    updated.minutes = 0;
    Check(SaveSettings(config, updated) == ERROR_INVALID_PARAMETER && !LoadSettings(config, initial) && initial.minutes == 7,
          "invalid settings did not replace previous settings");
    Settings badDays = configSaved;
    badDays.keepDays = 0;
    Check(SaveSettings(config, badDays) == ERROR_INVALID_PARAMETER, "retention of zero days is rejected");
    const std::wstring corruptConfig = Join(root, L"corrupt-config");
    NewDirectory(corruptConfig);
    WriteFixture(Join(corruptConfig, L"settings.ini"), "not UTF-16");
    Check(LoadSettings(corruptConfig, initial) == ERROR_INVALID_DATA && !initial.enabled, "bad settings fail closed");
    const std::wstring legacy = Join(root, L"legacy-config");
    NewDirectory(legacy);
    {
        const std::wstring body = std::wstring(L"\xfeff[NXBackup]\r\nEnabled=1\r\nMinutes=5\r\nSave=1\r\nRoot=") +
                                  Join(root, L"legacy-backup") + L"\r\n";
        HANDLE h = CreateFileW(Join(legacy, L"settings.ini").c_str(), GENERIC_WRITE, 0, NULL, CREATE_NEW,
                               FILE_ATTRIBUTE_NORMAL, NULL);
        Check(h != INVALID_HANDLE_VALUE, "could not create legacy settings");
        DWORD written = 0;
        const BOOL ok = WriteFile(h, body.data(), static_cast<DWORD>(body.size() * sizeof(wchar_t)), &written, NULL);
        CloseHandle(h);
        Check(ok && written == body.size() * sizeof(wchar_t), "could not write legacy settings");
    }
    Settings upgraded;
    Check(!LoadSettings(legacy, upgraded) && upgraded.minutes == 5 && upgraded.enabled &&
          upgraded.keepDays == kDefaultKeepDays,
          "a 1.x settings file still loads; Save= is ignored and retention defaults to five days");

    // A 2.0 file has no KeepDays line and must not fail: it keeps the default.
    const std::wstring v20 = Join(root, L"v20-config");
    NewDirectory(v20);
    {
        const std::wstring body = std::wstring(L"\xfeff[NXBackup]\r\nEnabled=1\r\nMinutes=9\r\nRoot=") +
                                  Join(root, L"v20-backup") + L"\r\n";
        HANDLE h = CreateFileW(Join(v20, L"settings.ini").c_str(), GENERIC_WRITE, 0, NULL, CREATE_NEW,
                               FILE_ATTRIBUTE_NORMAL, NULL);
        Check(h != INVALID_HANDLE_VALUE, "could not create 2.0 settings");
        DWORD written = 0;
        const BOOL ok = WriteFile(h, body.data(), static_cast<DWORD>(body.size() * sizeof(wchar_t)), &written, NULL);
        CloseHandle(h);
        Check(ok && written == body.size() * sizeof(wchar_t), "could not write 2.0 settings");
    }
    Settings from20;
    Check(!LoadSettings(v20, from20) && from20.minutes == 9 && from20.keepDays == kDefaultKeepDays,
          "2.0 settings gain the default retention without losing their values");

    // Backup file naming: <stem>_bak.prt and deduplication inside one batch.
    std::vector<std::wstring> taken;
    std::wstring name = BackupFileFor(Item(first), taken);
    Check(name == L"plate_bak.prt", "backup name carries the _bak suffix");
    taken.push_back(name);
    Check(BackupFileFor(Item(second), taken) == L"plate_bak-2.prt", "same basename is deduplicated");
    taken.push_back(L"plate_bak-2.prt");
    Check(BackupFileFor(Item(L"D:\\长目录\\板筋 件.PRT"), taken) == L"板筋 件_bak.prt", "unicode stem preserved");
    Part unnamed;
    Check(BackupFileFor(unnamed, taken) == L"未命名_bak.prt", "unsaved part still gets a name");

    // One folder per day, exports sitting directly inside it. No per-run subdirectory any more.
    const std::wstring locked = Join(root, L"locked.prt");
    const std::string a = Bytes(first), b = Bytes(second);
    Check(a != b && !a.empty() && !b.empty(), "distinct nonempty fixture contents");
    Settings rootSettings;
    rootSettings.root = Join(root, L"归档批次");
    std::wstring folder;
    Check(!PrepareBatch(rootSettings.root, folder), "dated folder created");
    SYSTEMTIME now;
    GetLocalTime(&now);
    wchar_t day[16];
    swprintf_s(day, 16, L"%04d-%02d-%02d", now.wYear, now.wMonth, now.wDay);
    Check(FileStem(folder) == std::wstring(day), "the batch folder is named after today");
    Check(Join(folder, L"plate_bak.prt") == folder + L"\\plate_bak.prt", "exports live directly in the dated folder");
    std::vector<Entry> entries;
    Entry ok;
    ok.source = first;
    ok.file = L"plate_bak.prt";
    ok.objects = 42;
    ok.dirty = true;
    entries.push_back(ok);
    Entry skipped;
    skipped.status = NoGeometry;
    skipped.source = second;
    entries.push_back(skipped);
    Entry assembly;
    assembly.status = AssemblySkipped;
    assembly.source = locked;
    assembly.assembly = true;
    entries.push_back(assembly);
    WriteFixture(Join(folder, L"plate_bak.prt"), a);
    Result published;
    Check(!CommitBatch(folder, entries, published), "batch committed");
    Check(published.state == Partial && published.exported == 1 && published.skipped == 2 &&
          published.failed == 0 && published.dirty == 1 && published.folder == folder, "published counts");
    Check(Bytes(Join(folder, L"plate_bak.prt")) == a, "exported file stays in place byte for byte");
    const std::string manifest = Bytes(Join(folder, L"manifest.csv"));
    const char* expected[] = { "EXPORTED", "NO_GEOMETRY", "ASSEMBLY_NO_GEOMETRY", "backup_file", "unsaved_edits" };
    for (size_t i = 0; i < sizeof(expected) / sizeof(expected[0]); ++i)
        Check(manifest.find(expected[i]) != std::string::npos, expected[i]);
    Check(Bytes(first) == a && Bytes(second) == b, "sources remained unchanged");

    // A second round on the same day must overwrite, not add a second copy.
    std::vector<Entry> second_round;
    Entry again;
    again.source = first;
    again.file = L"plate_bak.prt";
    again.objects = 43;
    second_round.push_back(again);
    Check(!CommitBatch(folder, second_round, published) && published.state == Completed, "second round committed");
    Check(PrtCount(folder) == 1, "a part keeps exactly one backup per day");
    Check(Bytes(Join(folder, L"manifest.csv")).find("NO_GEOMETRY") == std::string::npos,
          "the manifest describes the newest round only");

    // Export staging: a temp name, published over the previous backup only on success.
    const std::wstring temp = TempExportFor(L"plate_bak.prt", 1);
    Check(temp == L"plate_bak~tmp.prt" && TempExportFor(L"plate_bak-2.prt", 3) == L"plate_bak-2~tmp-3.prt",
          "temp names never collide with a published backup");
    const std::wstring fresh = Join(folder, temp);
    WriteFixture(fresh, "newer export");
    std::wstring kept;
    Check(PublishExport(fresh, Join(folder, L"plate_bak.prt"), kept), "a successful export replaces the old backup");
    Check(kept.empty() && Bytes(Join(folder, L"plate_bak.prt")) == "newer export", "backup holds the newest export");
    WriteFixture(Join(folder, L"plate_bak~tmp-2.prt"), "orphan");
    ClearStaleTemps(folder);
    Check(GetFileAttributesW(Join(folder, L"plate_bak~tmp-2.prt").c_str()) == INVALID_FILE_ATTRIBUTES &&
          GetFileAttributesW(Join(folder, L"plate_bak.prt").c_str()) != INVALID_FILE_ATTRIBUTES,
          "leftover temp exports are cleaned, published backups are not");

    // A failed export must never damage the backup that is already there.
    {
        HANDLE hold = CreateFileW(Join(folder, L"plate_bak.prt").c_str(), GENERIC_READ, 0, NULL,
                                  OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
        WriteFixture(Join(folder, L"plate_bak~tmp-3.prt"), "attempt");
        const bool moved = PublishExport(Join(folder, L"plate_bak~tmp-3.prt"), Join(folder, L"plate_bak.prt"), kept);
        if (hold != INVALID_HANDLE_VALUE) CloseHandle(hold);
        Check(!moved && kept == Join(folder, L"plate_bak~tmp-3.prt"), "a locked backup is reported, not lost");
        Check(Bytes(Join(folder, L"plate_bak.prt")) == "newer export", "the previous backup survived the failed move");
        ClearStaleTemps(folder);
    }

    // An assembly that does have its own geometry exports, but the manifest says the structure is missing.
    std::wstring asmFolder;
    Check(!PrepareBatch(rootSettings.root, asmFolder), "second batch folder resolved");
    std::vector<Entry> asmEntries;
    Entry asmEntry;
    asmEntry.status = ExportedNoStructure;
    asmEntry.assembly = true;
    asmEntry.source = L"D:\\models\\asm.prt";
    asmEntry.file = L"asm_bak.prt";
    asmEntry.objects = 3;
    asmEntries.push_back(asmEntry);
    WriteFixture(Join(asmFolder, L"asm_bak.prt"), "asm export");
    Result asmResult;
    Check(!CommitBatch(asmFolder, asmEntries, asmResult) && asmResult.state == Completed &&
          asmResult.exported == 1 && asmResult.failed == 0, "assembly export counts as exported");
    Check(Bytes(Join(asmFolder, L"manifest.csv")).find("EXPORTED_ASSEMBLY_NO_STRUCTURE") != std::string::npos,
          "manifest names the assembly caveat");

    // Retention: only YYYY-MM-DD folders of ours are pruned, and only once they are old enough.
    const std::wstring retention = Join(root, L"保留测试");
    NewDirectory(retention);
    const std::wstring staleA = Join(retention, L"2020-01-01");   // Holds a user file: must survive.
    const std::wstring staleB = Join(retention, L"2020-01-02");
    const std::wstring staleC = Join(retention, L"2020-01-03");
    const std::wstring freshDay = Join(retention, L"2099-12-31");
    const std::wstring notOurs = Join(retention, L"我的图纸");
    const wchar_t* dirs[] = { staleA.c_str(), staleB.c_str(), staleC.c_str(), freshDay.c_str(), notOurs.c_str() };
    for (int i = 0; i < 5; ++i) Check(CreateDirectoryW(dirs[i], NULL) != 0, "retention fixture folder");
    WriteFixture(Join(staleA, L"plate_bak.prt"), "old");
    WriteFixture(Join(staleA, L"manifest.csv"), "old manifest");
    WriteFixture(Join(staleA, L"note.txt"), "user file");
    WriteFixture(Join(staleB, L"other_bak.prt"), "old");
    WriteFixture(Join(staleC, L"third_bak.prt"), "old");
    WriteFixture(Join(staleC, L"manifest.csv"), "old manifest");
    WriteFixture(Join(notOurs, L"keep.prt"), "mine");
    unsigned removed = 0;
    // The day in the folder name decides, not the folder timestamp: these 2020 folders were created
    // a moment ago (fresh write time) and must still count as old.
    Check(!PruneFolders(retention, 5, removed) && removed == 2, "folders past the window are removed");
    Check(GetFileAttributesW(staleB.c_str()) == INVALID_FILE_ATTRIBUTES &&
          GetFileAttributesW(staleC.c_str()) == INVALID_FILE_ATTRIBUTES, "the older day folders are gone");
    Check(GetFileAttributesW(freshDay.c_str()) != INVALID_FILE_ATTRIBUTES &&
          GetFileAttributesW(notOurs.c_str()) != INVALID_FILE_ATTRIBUTES,
          "future and foreign folders are untouched");
    Check(GetFileAttributesW(Join(notOurs, L"keep.prt").c_str()) != INVALID_FILE_ATTRIBUTES,
          "a folder the user created keeps its files");
    Check(GetFileAttributesW(staleA.c_str()) != INVALID_FILE_ATTRIBUTES &&
          GetFileAttributesW(Join(staleA, L"note.txt").c_str()) != INVALID_FILE_ATTRIBUTES,
          "a day folder holding a user file is left in place");
    Check(GetFileAttributesW(Join(staleA, L"plate_bak.prt").c_str()) == INVALID_FILE_ATTRIBUTES,
          "our own backups are removed even when the folder stays");

    // Change detection state.
    const std::wstring stateDir = Join(root, L"state-dir");
    NewDirectory(stateDir);
    std::vector<Part> clean;
    clean.push_back(Item(first));
    LastState last;
    last.folder = folder;
    std::vector<Entry> archivedEntries;
    Entry archivedFirst;
    archivedFirst.source = first;
    archivedFirst.file = L"plate_bak.prt";
    archivedFirst.objects = 7;
    archivedFirst.hidden = 2;
    archivedEntries.push_back(archivedFirst);
    Check(!SaveState(stateDir, last, clean, archivedEntries), "state written");
    LastState loaded;
    Check(!LoadState(stateDir, loaded) && loaded.folder == folder && loaded.parts.size() == 1 &&
          loaded.parts[0].source == first, "state round trip");
    Check(loaded.parts[0].file == L"plate_bak.prt" && loaded.parts[0].objects == 7 &&
          loaded.parts[0].hidden == 2, "the state remembers which file backs up each part");
    Check(SameAsLastBatch(clean, loaded), "unchanged session is detected");

    // A part the last round archived, with its file still on disk and the source untouched, is
    // carried forward instead of exported again. This is what makes a round cheap when one part of
    // twenty changed: nineteen links, one export.
    {
        PartState carried;
        Check(Carryable(clean[0], loaded, carried) && carried.file == L"plate_bak.prt",
              "an unchanged archived part can be carried forward");
        Part dirtyPart = clean[0];
        dirtyPart.dirty = true;
        Check(!Carryable(dirtyPart, loaded, carried), "a part with unsaved edits is always exported");
        Part neverArchived = clean[0];
        neverArchived.source = Join(root, L"model-A\\other.prt");
        Check(!Carryable(neverArchived, loaded, carried), "a part the last round never archived is exported");

        // Same part, but its file on disk has moved on since the round that archived it: the old
        // backup is no longer the current state, so the part has to be exported again.
        const std::wstring evolving = Join(root, L"model-A\\evolving.prt");
        WriteFixture(evolving, "first state");
        std::vector<Part> before;
        before.push_back(Item(evolving));
        LastState round;
        round.folder = folder;
        std::vector<Entry> beforeEntries;
        Entry beforeEntry;
        beforeEntry.source = evolving;
        beforeEntry.file = L"evolving_bak.prt";
        beforeEntries.push_back(beforeEntry);
        Check(!SaveState(stateDir, round, before, beforeEntries), "state for the evolving part written");
        Check(Carryable(before[0], round, carried), "the archived part carries while its file is untouched");
        {
            std::ofstream grow(evolving.c_str(), std::ios::binary | std::ios::app);
            grow << " and more";
        }
        Check(!Carryable(before[0], round, carried), "a part whose file changed is exported");
    }

    // Carrying a file forward: same bytes in the new folder, and the earlier backup is not disturbed.
    {
        const std::wstring from = Join(root, L"carry-from");
        const std::wstring to = Join(root, L"carry-to");
        NewDirectory(from);
        NewDirectory(to);
        WriteFixture(Join(from, L"part_bak.prt"), "archived bytes");
        std::wstring note;
        Check(CarryForward(from, L"part_bak.prt", to, L"part_bak.prt", note),
              "an existing backup is carried into the new folder");
        Check(Bytes(Join(to, L"part_bak.prt")) == "archived bytes", "the carried file holds the same bytes");
        Check(Bytes(Join(from, L"part_bak.prt")) == "archived bytes", "the earlier backup is left in place");
        // Publishing over a carried file replaces the directory entry, so the earlier folder keeps
        // its own bytes. This is what makes linking safe rather than a way to rewrite history.
        WriteFixture(Join(to, L"part~tmp.prt"), "newer export");
        Check(PublishExport(Join(to, L"part~tmp.prt"), Join(to, L"part_bak.prt"), note),
              "a newer export replaces the carried file");
        Check(Bytes(Join(to, L"part_bak.prt")) == "newer export", "the new folder holds the newest export");
        Check(Bytes(Join(from, L"part_bak.prt")) == "archived bytes",
              "replacing a carried backup never reaches into the earlier folder");
        Check(!CarryForward(from, L"missing.prt", to, L"part_bak.prt", note),
              "a backup that no longer exists is not carried");
        Check(!note.empty(), "a failed carry says why, so the part is exported instead");
        Check(CarryForward(from, L"part_bak.prt", from, L"part_bak.prt", note),
              "same folder and name is already the right file");
    }
    std::vector<Part> dirty = clean;
    dirty[0].dirty = true;
    Check(!SameAsLastBatch(dirty, loaded), "unsaved edits always export");
    Sleep(20);
    std::ofstream touch(first.c_str(), std::ios::binary | std::ios::app);
    touch << "x";
    touch.close();
    Check(!SameAsLastBatch(clean, loaded), "a newer on-disk file forces a new batch");
    std::cout << "PASS: paths and settings, 1.x upgrade, _bak naming, manifest, publication, change detection\n";
}

void SetUpParts(const std::wstring& first, const std::wstring& second) {
    fakeParts.clear();
    fakeParts.push_back(FakePart{ Ansi(first), false, false, false, false, 0 });
    fakeParts.push_back(FakePart{ Ansi(second), true, false, false, false, 0 });
}

void SchedulerTests(const std::wstring& root, const std::wstring& first, const std::wstring& second) {
    const std::wstring config = Join(root, L"GUI-state");
    Check(SetEnvironmentVariableW(L"NXPARTBACKUP_CONFIG_DIR", config.c_str()) != 0, "isolated config override");
    Settings settings;
    settings.enabled = true;
    settings.minutes = 1;
    settings.root = Join(root, L"timed-backup");
    Check(!SaveSettings(config, settings), "seed settings for timer");
    fakeParent = CreateWindowExW(0, L"STATIC", L"", WS_POPUP, 0, 0, 64, 64, NULL, NULL, GetModuleHandleW(NULL), NULL);
    Check(fakeParent != NULL, "could not create mock NX window");
    SetUpParts(first, second);
    const std::string a0 = Bytes(first), b0 = Bytes(second);
    fakeBusy = true;
    ufInitialized = true; // An already-initialized Open C environment does not mean NX is busy.
    int code = -1;
    const ULONGLONG before = GetTickCount64();
    ufsta(NULL, &code, 0);
    Check(code == 0 && g && g->registered && g->settings.enabled && g->timer && !g->timerError,
          "startup registers the action, starts scheduler and restores settings");
    Check(g->due >= before + 60000, "first run is due after one minute");
    Check(PumpUntil([] { return g->sawPulse; }, 8000, true), "scheduler must work without WM_TIMER dispatch");
    std::cout << "Waiting for the real one-minute interval (ignoring WM_TIMER)..." << std::endl;
    Check(PumpUntil([] { return g->waiting.reason == WaitReason::NxLocked; }, 69000, true), "timer did not report NX lock");
    Check(GetTickCount64() >= before + 60000 && !g->batch.active && queryCount == 0 && lockChecks != 0,
          "busy mock NX deferred the scheduled backup");
    fakeBusy = false;
    EnableWindow(fakeParent, FALSE);
    Check(PumpUntil([] { return g->waiting.reason == WaitReason::ModalWindow; }, 6000, true) && queryCount == 0,
          "disabled NX window deferred the scheduled backup");
    EnableWindow(fakeParent, TRUE);
    // The round is announced before it starts: the notice goes up, and no export may run until the
    // announced delay has passed. This replaces v3.3's "wait until the user pauses", which could
    // postpone a round indefinitely and left the user without an explanation.
    Check(PumpUntil([] { return g->noticeUntil != 0; }, 30000, true), "the round was not announced");
    Check(g->noticeUntil > GetTickCount64(), "the notice must point at a future moment");
    Check(g->waiting.reason == WaitReason::NoticeShown, "the status line says a warning was shown");
    Check(exportCalls == 0, "no export may run before the announced delay is over");
    Check(Bytes(Join(g->logDirectory, L"backup.log")).find("[notice]") != std::string::npos,
          "the warning is written to the log as well");
    Check(PumpUntil([] { return !g->batch.active && g->last.state == Completed; }, 30000, true),
          "deferred backup did not run after unlock");
    Check(g->noticeUntil == 0, "the announcement is cleared once the round starts");
    Check(g->last.exported == 2 && g->last.dirty == 1, "scheduled batch exported both parts, one with unsaved edits");
    Check(exportCalls == 2, "one export call per part");
    const std::wstring batch = g->last.folder;
    Check(Bytes(Join(batch, L"plate_bak.prt")) == a0, "clean part exported as stored");
    Check(Bytes(Join(batch, L"plate_bak-2.prt")) == b0 + kUnsavedMarker,
          "export of the edited part carries the unsaved in-memory state");
    Check(Bytes(second) == b0, "the source part was never written by the backup");
    Check(fakeParts[1].dirty, "the part still reports unsaved edits, so Ctrl+Z history is untouched");
    Check(Bytes(Join(batch, L"manifest.csv")).find("EXPORTED") != std::string::npos, "manifest records the export");
    Check(g->recentBatch == batch && g->due > GetTickCount64() + 50000, "recent batch and next countdown");
    Check(ufInitialized && initCount == 0 && terminateCount == 0, "did not terminate host Open C session");
    Check(PrtCount(batch) == 2, "both parts landed directly in the dated folder, nothing else");
    // Hidden content is content: the mock marks object 1 of every part as sitting on a switched-off
    // layer and object 2 as blanked, so each exported part must report two hidden objects while the
    // export itself still succeeds. Nothing may be dropped for being invisible.
    {
        const std::string manifest = Bytes(Join(batch, L"manifest.csv"));
        Check(manifest.find("hidden_objects") != std::string::npos,
              "the manifest says how much of the backup is hidden");
        Check(manifest.find(",2,2,") != std::string::npos,
              "each exported part counts its two objects and both as hidden");
    }

    // An idle session must not pile up identical batches. The first round could not record the part
    // that still had unsaved edits, so one more round runs after the user saves, then it stays quiet.
    SetUpParts(first, second);
    fakeParts[1].dirty = false;
    g->due = 0;
    const ULONGLONG firstStamp = g->last.stamp;
    Check(PumpUntil([&] { return !g->batch.active && g->last.stamp != firstStamp; }, 15000, true),
          "the newly saved part did not trigger a new round");
    // Only the part that had unsaved edits is exported this time: the other one is unchanged on
    // disk and was already archived, so it is carried forward instead of exported again.
    Check(exportCalls == 3, "the second round exported only the part that had unsaved edits");
    Check(g->last.exported == 1 && g->last.reused == 1,
          "one part exported, the unchanged one carried forward");
    // Same day, same folder: the round overwrote its own backups instead of adding new ones.
    Check(g->last.folder == batch && PrtCount(batch) == 2, "a second round on the same day overwrites");
    Check(Bytes(Join(batch, L"plate_bak.prt")) == a0, "the clean part's backup still holds its only version");
    const ULONGLONG secondStamp = g->last.stamp;
    g->due = 0;
    Check(PumpUntil([&] { return g->last.state == Unchanged; }, 8000, true), "unchanged session skipped the round");
    Check(g->last.folder == batch && g->last.stamp == secondStamp && exportCalls == 3,
          "no new round and no new export");
    std::cout << "unchanged skip: state=" << g->last.state << " exportCalls=" << exportCalls << std::endl;

    // A save (or any on-disk change) makes the session interesting again.
    {
        std::ofstream out(first.c_str(), std::ios::binary | std::ios::app);
        out << "saved";
    }
    g->due = 0;
    Check(PumpUntil([&] { return !g->batch.active && g->last.stamp != secondStamp; }, 15000, true),
          "on-disk change did not trigger a new round");
    // Again only the file that moved is exported; the untouched part is carried forward.
    Check(g->last.state == Completed && exportCalls == 4,
          "a changed file exported only that part, the other one was carried forward");
    Check(g->last.exported == 1 && g->last.reused == 1, "exactly one export and one carry this round");
    Check(PrtCount(batch) == 2, "three rounds, still two files");

    // Manual run from the dialog, with an assembly and a geometry-less part in the session.
    SetUpParts(first, second);
    fakeParts.push_back(FakePart{ Ansi(L"D:\\models\\asm.prt"), false, true, true, false, 0 });
    fakeParts.push_back(FakePart{ Ansi(L"D:\\models\\blank.prt"), false, false, true, false, 0 });
    SetThreadpoolTimer(g->timer, NULL, 0, 0);
    WaitForThreadpoolTimerCallbacks(g->timer, TRUE);
    Check(PumpUntil([] { return true; }, 0), "drain any already posted pulse");
    g->inDialog = true;
    HWND dialog = CreateDialogParamW(g->module, MAKEINTRESOURCEW(IDD_NXBACKUP), fakeParent, DialogProc, 0);
    Check(dialog != NULL && ReadControl(dialog, IDC_ROOT) == settings.root && ReadControl(dialog, IDC_MINUTES) == L"1" &&
          ReadControl(dialog, IDC_KEEP_DAYS) == L"5" &&
          !ReadControl(dialog, IDC_SCHEDULE).empty() && IsWindowEnabled(GetDlgItem(dialog, IDC_OPEN_BATCH)) &&
          GetDlgItem(dialog, IDC_MODE_NOTE) != NULL,
          "dialog loads settings, retention and explains the export mode");
    const ULONGLONG due = g->due;
    Check(ApplyDialog(dialog, false) && g->due == due, "unchanged settings do not reset countdown");
    CheckDlgButton(dialog, IDC_ENABLED, BST_UNCHECKED);
    const unsigned beforeManual = exportCalls;
    const ULONGLONG beforeManualStamp = g->last.stamp;
    SendMessageW(dialog, WM_COMMAND, IDC_RUN, 0);
    Check(g->settings.root == settings.root && g->due == 0, "manual run kept the folder and stopped the countdown");
    RunBatch("manual batch did not finish");
    // `first` was appended to in the previous round, so it has moved on disk and has to be exported
    // again; `second` has not been touched since it was archived and is carried forward. The
    // assembly and the empty part are still reported as skipped, and the folder still describes the
    // current session, which is what a manual run asks for.
    Check(g->last.stamp != beforeManualStamp && g->last.exported == 1 && g->last.reused == 1 &&
          g->last.skipped == 2 && g->last.failed == 0,
          "manual batch exported the changed part, carried the unchanged one and skipped the assembly and empty part");
    Check(exportCalls == beforeManual + 1, "only the changed part reached NX, the assembly and empty part never did");
    Check(Bytes(Join(g->last.folder, L"plate_bak.prt")) == Bytes(first),
          "the fresh export holds the current disk state of the changed part");
    Check(Bytes(Join(g->last.folder, L"plate_bak-2.prt")) == b0 + kUnsavedMarker,
          "the carried backup of the untouched part still holds its archived bytes");
    Check(GetFileAttributesW(Join(g->last.folder, L"blank_bak.prt").c_str()) == INVALID_FILE_ATTRIBUTES,
          "no file for the geometry-less part");
    const std::string manualManifest = Bytes(Join(g->last.folder, L"manifest.csv"));
    Check(manualManifest.find("REUSED") != std::string::npos,
          "the manifest says the part was carried forward, not exported");
    Check(manualManifest.find("ASSEMBLY_NO_GEOMETRY") != std::string::npos &&
          manualManifest.find("NO_GEOMETRY") != std::string::npos, "manifest explains both skips");
    UpdateDialog(dialog);
    Check(IsWindow(dialog) && ReadControl(dialog, IDC_STATUS) == ResultText(g->last),
          "dialog shows the finished batch");

    // A manual run must never carry a part that has unsaved edits forward: the click is the user
    // asking for the current in-memory state to be archived, and only an export can do that.
    {
        const unsigned beforeDirtyExports = exportCalls;
        fakeParts[1].dirty = true;
        SendMessageW(dialog, WM_COMMAND, IDC_RUN, 0);
        RunBatch("manual batch with unsaved edits did not finish");
        // The stamp is a tick count, and two rounds can land inside the same 15.6 ms tick on a fast
        // machine, so the round is identified by its own counters rather than by the stamp alone.
        Check(exportCalls == beforeDirtyExports + 1 && g->last.exported == 1 && g->last.reused == 1,
              "a manual run exports the part with unsaved edits and carries the untouched one");
        Check(Bytes(Join(g->last.folder, L"plate_bak-2.prt")) == b0 + kUnsavedMarker,
              "the fresh export carries the unsaved in-memory state");
        fakeParts[1].dirty = false;
    }

    // An export failure is reported per part instead of losing the whole batch. Both parts have to
    // be exported for this: an unchanged one would be carried forward and never reach NX, so the
    // round would not exercise "one part failed, the other still got exported".
    fakeParts[0].failExport = true;
    fakeParts[0].failCode = 580079;
    fakeParts[0].dirty = true;
    fakeParts[1].dirty = true;
    SendMessageW(dialog, WM_COMMAND, IDC_RUN, 0);
    RunBatch("failing batch did not finish");
    Check(g->last.state == Partial && g->last.failed == 1 && g->last.exported == 1, "export failure counted");
    Check(Bytes(Join(g->last.folder, L"manifest.csv")).find("EXPORT_FAILED") != std::string::npos,
          "manifest records the failed part");
    // Names are reserved for the whole round, so a failing part keeps the name it was given and
    // its previous backup stays untouched: a bad round never costs a good copy.
    Check(PrtCount(Join(g->last.folder, L".")) == 2, "the failing part kept its earlier backup");
    Check(Bytes(Join(g->last.folder, L"plate_bak.prt")) == Bytes(first),
          "the failed part's backup from the previous round survived unchanged");
    Check(Bytes(Join(g->last.folder, L"plate_bak-2.prt")) == b0 + kUnsavedMarker,
          "the part that did export replaced its own file");
    Check(GetFileAttributesW(Join(g->last.folder, L"plate_bak~tmp.prt").c_str()) == INVALID_FILE_ATTRIBUTES &&
          GetFileAttributesW(Join(g->last.folder, L"plate_bak-2~tmp.prt").c_str()) == INVALID_FILE_ATTRIBUTES,
          "no temporary export file is left behind");

    fakeParts.clear();
    SendMessageW(dialog, WM_COMMAND, IDC_RUN, 0);
    Check(g->last.state == NoParts, "no-parts result is visible");

    // A partially loaded part cannot be cycled by NX at all. Saying "no geometry" would quietly
    // drop it from every backup, so it must be reported as a failure with a plain explanation.
    // The mock reports an empty object list for such a part, which is exactly what NX does.
    fakePartial = true;
    fakeParts.clear();
    fakeParts.push_back(FakePart{ Ansi(first), false, false, true, false, 0 });
    fakeParts.push_back(FakePart{ Ansi(second), false, false, true, false, 0 });
    SendMessageW(dialog, WM_COMMAND, IDC_RUN, 0);
    RunBatch("partially loaded batch did not finish");
    Check(g->last.failed == 2 && g->last.exported == 0,
          "a partially loaded part fails instead of pretending to be empty");
    Check(Bytes(Join(g->last.folder, L"manifest.csv")).find("NO_GEOMETRY") == std::string::npos,
          "a partially loaded part is not reported as an empty part");
    fakePartial = false;

    // A part can also yield tags NX no longer considers alive (probe27 saw one on a real export:
    // asking for its body kind answered "EID does not exist"). Probe28/29 showed such a tag neither
    // fails the export nor adds anything, but it must not be counted as an object either: the
    // manifest's object count should say how much geometry NX really copied. The rest of the part
    // has to come through untouched.
    fakeDeadTag = true;
    SetUpParts(first, second);
    SendMessageW(dialog, WM_COMMAND, IDC_RUN, 0);
    RunBatch("dead-tag batch did not finish");
    Check(g->last.state == Completed && g->last.failed == 0,
          "a dead tag must not disturb the part it belongs to");
    Check(Bytes(Join(g->last.folder, L"plate_bak.prt")) == Bytes(first),
          "the live object of a part holding a dead tag was still exported");
    Check(Bytes(Join(g->last.folder, L"manifest.csv")).find(",1,0,") != std::string::npos,
          "the dead tag is not counted as an object, the live one is");
    fakeDeadTag = false;

    fakeManaged = true;
    SetUpParts(first, second);
    SendMessageW(dialog, WM_COMMAND, IDC_RUN, 0);
    Check(g->last.state == ManagedMode, "Teamcenter mock rejection");
    fakeManaged = false;
    const std::string log = Bytes(Join(config, L"backup.log"));
    Check(log.find("NX Part Backup 3.4") != std::string::npos && log.find("[scheduler]") != std::string::npos &&
          log.find("[menu]") != std::string::npos && log.find("[settings]") != std::string::npos &&
          log.find("[manual]") != std::string::npos && log.find("[export]") == std::string::npos,
          "log records startup, scheduler, menu, settings and manual outcome");
    DestroyWindow(dialog);
    g->inDialog = false;
    ufusr_cleanup();
    Check(g == NULL, "scheduler cleanup");
    DestroyWindow(fakeParent);
    std::cout << "PASS: one-minute schedule, export batches, unchanged skip, assembly and empty skips, "
                 "failure reporting, cleanup\n";
}
}  // namespace

extern "C" int UF_is_initialized(void) { CheckUi(); return ufInitialized ? 1 : 0; }
extern "C" int UF_initialize(void) { CheckUi(); ++initCount; ufInitialized = true; return 0; }
extern "C" int UF_terminate(void) { CheckUi(); ++terminateCount; ufInitialized = false; return 0; }
extern "C" void* UF_UI_get_default_parent(void) { CheckUi(); return fakeParent; }
extern "C" int UF_UI_ask_lock_status(void) { CheckUi(); ++lockChecks; return fakeBusy ? UF_UI_LOCK : UF_UI_UNLOCK; }
extern "C" int UF_is_ugmanager_active(logical* active) { CheckUi(); *active = fakeManaged; return 0; }
extern "C" int UF_PART_ask_num_parts(void) { CheckUi(); ++queryCount; return static_cast<int>(fakeParts.size()); }
extern "C" tag_t UF_PART_ask_nth_part(int index) { CheckUi(); return static_cast<tag_t>(index + 1); }
extern "C" logical UF_PART_is_modified(tag_t tag) { CheckUi(); return fakeParts.at(tag - 1).dirty; }
extern "C" tag_t UF_PART_ask_display_part(void) {
    CheckUi();
    return fakeDisplay && !fakeParts.empty() ? 1 : NULL_TAG;
}
extern "C" int UF_PART_ask_part_name(tag_t tag, char* name) {
    CheckUi();
#if defined(MAX_FSPEC_BUFSIZE)
    const size_t size = MAX_FSPEC_BUFSIZE;
#else
    const size_t size = MAX_FSPEC_SIZE + 1;
#endif
    return strcpy_s(name, size, fakeParts.at(tag - 1).path.c_str());
}
extern "C" int UF_PART_set_display_part(tag_t) { CheckUi(); return 0; }
extern "C" tag_t UF_ASSEM_ask_work_part(void) { CheckUi(); return fakeParts.empty() ? NULL_TAG : 1; }
extern "C" int UF_ASSEM_set_work_part(tag_t) { CheckUi(); return 0; }
extern "C" tag_t UF_ASSEM_ask_root_part_occ(tag_t part) {
    CheckUi();
    return fakeParts.at(part - 1).assembly ? 900 : NULL_TAG;
}
extern "C" tag_t UF_OBJ_cycle_all(tag_t part, tag_t object) {
    CheckUi();
    const size_t index = object ? static_cast<size_t>(object % 100) : 0;
    const FakePart& mine = fakeParts.at(part - 1);
    if (mine.empty || index >= 2) return NULL_TAG;
    return static_cast<tag_t>(part * 100 + index + 1);
}
extern "C" int UF_OBJ_ask_type_and_subtype(tag_t object, int* type, int* subtype) {
    CheckUi();
    *type = object % 100 == 1 ? UF_solid_type : UF_line_type;
    *subtype = 0;
    return 0;
}
// Object 1 of each part sits on a switched-off layer, object 2 is blanked. Both are still part of
// the part and must be exported; the flags only feed the hidden_objects column of the manifest.
extern "C" int UF_OBJ_ask_display_properties(tag_t object, UF_OBJ_disp_props_t* props) {
    CheckUi();
    *props = UF_OBJ_disp_props_t();
    props->layer = object % 100 == 1 ? 5 : 1;
    props->blank_status = object % 100 == 2 ? UF_OBJ_BLANKED : UF_OBJ_NOT_BLANKED;
    return 0;
}
// A part can still yield tags that NX no longer considers alive; the export must skip them.
extern "C" int UF_OBJ_ask_status(tag_t object) {
    CheckUi();
    return (fakeDeadTag && object % 100 == 2) ? UF_OBJ_DELETED : UF_OBJ_ALIVE;
}
extern "C" int UF_LAYER_ask_status(const int layer_number, int* layer_status) {
    CheckUi();
    *layer_status = layer_number == 5 ? UF_LAYER_INACTIVE_LAYER : UF_LAYER_WORK_LAYER;
    return 0;
}
extern "C" int UF_PART_is_loaded(const char* part_name) {
    CheckUi();
    (void)part_name;
    return fakePartial ? 2 : 1;
}
extern "C" int UF_PART_export_with_options(const char* part_name, int num_objects,
                                           tag_t* object_array, UF_PART_export_options_t* options) {
    CheckUi();
    Check(part_name && *part_name, "export needs a destination");
    Check(num_objects > 0 && object_array, "export needs objects");
    Check(options && options->new_part == TRUE, "export must create a new part (部件规格：新建)");
    Check(options->params_mode == UF_PART_maintain_all_params, "export must keep all parameters (保留所有参数)");
    Check(options->expression_mode == UF_PART_copy_exp_deeply, "export must copy referenced expressions (复制被引用项)");
    const size_t owner = object_array[0] / 100;
    Check(owner >= 1 && owner <= fakeParts.size(), "export objects belong to a loaded part");
    FakePart& source = fakeParts[owner - 1];
    const std::wstring destination = Wide(part_name);
    // NX refuses an existing target, so a round that wants to replace yesterday's backup has to
    // export under a temp name. Seeing a published name here means a backup could be lost.
    Check(GetFileAttributesW(destination.c_str()) == INVALID_FILE_ATTRIBUTES,
          "export target must not exist yet, not even a previous backup");
    Check(destination.find(L"~tmp") != std::wstring::npos, "exports go to a temp name first");
    ++exportCalls;
    exportTargets.push_back(destination);
    if (source.failExport) return source.failCode;
    std::string content = Bytes(Wide(source.path));
    if (source.dirty) content += kUnsavedMarker;
    HANDLE h = CreateFileW(destination.c_str(), GENERIC_WRITE, 0, NULL, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, NULL);
    if (h == INVALID_HANDLE_VALUE) return kErrorFileExists;
    DWORD written = 0;
    WriteFile(h, content.data(), static_cast<DWORD>(content.size()), &written, NULL);
    CloseHandle(h);
    return written == content.size() ? 0 : 1;
}
extern "C" int UF_get_fail_message(int code, char* message) {
    CheckUi();
    return strcpy_s(message, 133, code == 580079 ? "Attempt to delete an object which is still referenced"
                                                 : "mock failure");
}
extern "C" void UF_free(void* memory) {
    free(memory);
}
extern "C" int UF_MB_add_actions(UF_MB_action_t* actions) {
    CheckUi();
    // The menu offers both entries; a build that forgets one of them would silently lose a command.
    return actions && actions[0].action_name && actions[0].action_cb.cb &&
           strcmp(actions[0].action_name, "NXPARTBK_OPEN_SETTINGS") == 0 &&
           actions[1].action_name && actions[1].action_cb.cb &&
           strcmp(actions[1].action_name, "NXPARTBK_RUN_NOW") == 0 &&
           !actions[2].action_name ? 0 : 1;
}

int wmain(int argc, wchar_t** argv) {
    try {
        uiThread = GetCurrentThreadId();
        wchar_t cwd[4096] = {};
        const DWORD length = GetCurrentDirectoryW(4096, cwd);
        Check(length && length < 4096, "working directory");
        const std::wstring root = Join(cwd, L"backup-test-" + std::to_wstring(GetCurrentProcessId()) + L"-" + std::to_wstring(GetTickCount64()));
        NewDirectory(root);
        NewDirectory(Join(root, L"model-A"));
        NewDirectory(Join(root, L"model-B"));
        NewDirectory(Join(root, L"中文来源"));
        const std::wstring first = Join(root, L"model-A\\plate.prt");
        const std::wstring second = Join(root, L"model-B\\plate.prt");
        const std::wstring unicodeSecond = Join(root, L"中文来源\\plate.prt");
        if (argc == 2 && GetFileAttributesW(Join(argv[1], L"plate.prt").c_str()) != INVALID_FILE_ATTRIBUTES &&
            GetFileAttributesW(Join(argv[1], L"other.prt").c_str()) != INVALID_FILE_ATTRIBUTES) {
            Check(CopyFileW(Join(argv[1], L"plate.prt").c_str(), first.c_str(), TRUE) &&
                  CopyFileW(Join(argv[1], L"other.prt").c_str(), second.c_str(), TRUE), "copy sample NX parts into test sandbox");
            std::cout << "Using two real .prt files produced by NX 2606\n";
        } else {
            WriteFixture(first, "model A bytes");
            WriteFixture(second, "model B bytes");
            std::cout << "Using synthetic disk fixtures\n";
        }
        Check(CopyFileW(second.c_str(), unicodeSecond.c_str(), TRUE) != 0, "Unicode source path fixture");
        CoreTests(root, first, unicodeSecond);
        SchedulerTests(root, first, second);
        std::cout << "All tests passed\n";
        return 0;
    } catch (const std::exception& e) {
        std::cerr << "FAIL: " << e.what() << " (Win32 last error " << GetLastError() << ")\n";
        return 1;
    }
}
