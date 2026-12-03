#ifndef NX_PART_BACKUP_CORE_H
#define NX_PART_BACKUP_CORE_H

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <string>
#include <vector>

// v3.3 makes a round incremental and keeps it out of the user's way. Two things used to block the
// NX thread without need: every round re-exported every open part as soon as one of them changed,
// and a round started the moment it fell due, even in the middle of a drag. Now a part whose file
// on disk is exactly what the last round archived is carried over instead of exported, and an
// export only starts after the user has paused for a moment (or at once when NX is in the
// background, where the work cannot be seen).
//
// v3.2 is the "install once" release: the installer writes USER_STARTUP into each NX
// installation's UGII\ugii_env.dat, so the DLL is loaded and ufsta() runs at every NX start.
// The same installer enumerates all NX releases on the machine and lets the user choose which
// ones to touch. The back-up behaviour is unchanged from v3.1.
//
// v3.1 backs parts up with NX "Export Part" (File > Export > Part, new part, all objects,
// keep all parameters, copy referenced expressions) instead of saving and copying files.
// The source part is never written to, so nothing changes for the user: no new undo barrier,
// no new "modified" state, no path change. Backups land in one folder per day and each part keeps
// exactly one file there: a later round overwrites it, so only the newest version survives.
//
// v3.1 also records how much of each export was invisible to the user. Object collection walks the
// part database (UF_OBJ_cycle_all covers every layer regardless of blank state or displayability),
// so blanked objects, objects on switched-off layers and objects scrolled out of the view are all
// exported. Entry::hidden counts the blanked / off-layer ones so the manifest can show the user that
// nothing was dropped. Objects on partially loaded parts cannot be read at all, so those parts fail
// loudly instead of being mistaken for empty ones.
namespace nxbackup {

const unsigned kDefaultMinutes = 15;
const unsigned kMaxMinutes = 1440;
const unsigned kDefaultKeepDays = 5;
const unsigned kMaxKeepDays = 3650;

struct Settings {
    Settings() : enabled(false), minutes(kDefaultMinutes), keepDays(kDefaultKeepDays) {}
    bool enabled;
    unsigned minutes;
    unsigned keepDays;   // Dated folders older than this many days are removed after a batch.
    std::wstring root;
};

struct Part {
    Part() : dirty(false), assembly(false), queryError(0), tag(0), unsaved(false), partial(false) {}
    std::wstring source;   // Native part path, empty when NX cannot report one.
    bool dirty;            // Part has edits that are not on disk yet.
    bool assembly;         // Part owns components; exporting it copies no structure.
    bool unsaved;          // Part was never written to disk.
    bool partial;          // Part is only partially loaded; its objects cannot be cycled.
    int queryError;
    unsigned tag;
};

enum EntryStatus {
    Exported,             // Exported, including any unsaved edits.
    ExportedNoStructure,  // Assembly part: own geometry exported, structure not included.
    Reused,               // Unchanged since the last round: the earlier backup stands in, nothing was exported.
    AssemblySkipped,      // Assembly without own geometry, nothing to export.
    NoGeometry,           // Part holds no exportable geometry.
    DuplicateName,        // Reserved for future use; names are deduplicated instead.
    ExportFailed
};

struct Entry {
    Entry() : status(Exported), objects(0), hidden(0), elapsedMs(0), dirty(false), assembly(false),
              reused(false), code(0), warning(0) {}
    EntryStatus status;
    std::wstring source;
    std::wstring file;   // Batch-relative export path, empty when nothing was written.
    std::wstring note;
    unsigned objects;
    unsigned hidden;     // Objects in the export that were blanked or on a switched-off layer.
    unsigned long long elapsedMs;
    bool dirty;
    bool assembly;
    bool reused;         // Carried over from an earlier folder instead of exported again.
    int code;            // NX return code, 0 when the call succeeded.
    int warning;         // NX warning such as UF_PART_warn_objects_not_copied, 0 when none.
};

enum State {
    Ready,
    NoParts,
    Completed,
    Partial,
    Failed,
    Cancelled,
    ManagedMode,
    NxQueryFailed,
    Unchanged
};

struct Result {
    Result() : state(Ready), exported(0), skipped(0), reused(0), failed(0), dirty(0),
                prunedDays(0), error(0), stamp(0) {}
    State state;
    unsigned exported, skipped, reused, failed, dirty;
    unsigned prunedDays;   // Dated folders removed by the retention rule after this batch.
    DWORD error;
    ULONGLONG stamp;       // Publish tick; tells two batches apart inside one dated folder.
    std::wstring folder;
    std::wstring pending;  // Export file kept when it could not replace the previous version.
};

// A batch spans several scheduler pulses so one huge part cannot freeze NX for minutes.
struct Batch {
    Batch() : active(false), index(0), started(0) {}
    bool active;
    std::wstring folder;   // The dated folder every export of this round lands in.
    size_t index;          // Cursor into todo.
    ULONGLONG started;
    std::vector<Part> parts;
    std::vector<std::wstring> files;  // Reserved backup name per part, fixed for the whole round.
    std::vector<Entry> entries;       // Parallel to parts; carried-forward parts are already filled in.
    std::vector<size_t> todo;         // Parts still needing an export, in the order they were opened.
    Result result;
};

// What the last round archived for one part: enough to tell "this file is already backed up" from
// "this part must be exported again", and to report the same object counts on a round that only
// carried the file forward.
struct PartState {
    PartState() : objects(0), hidden(0) {}
    std::wstring source;
    std::wstring fingerprint;
    std::wstring file;       // Name inside the previous round's folder; empty when it was not archived.
    unsigned objects;
    unsigned hidden;
};

// Remembers the last published batch so an idle session does not pile up identical copies.
struct LastState {
    std::wstring folder;
    std::vector<PartState> parts;
};

std::wstring Join(const std::wstring& base, const std::wstring& name);
bool AbsolutePath(const std::wstring& text, std::wstring& path);
bool IsNativePart(const std::wstring& path);
std::wstring FileStem(const std::wstring& path);
bool ParseMinutes(const std::wstring& text, unsigned& minutes);
bool ParseKeepDays(const std::wstring& text, unsigned& days);
std::wstring SettingsDirectory();
DWORD LoadSettings(const std::wstring& directory, Settings& settings);
DWORD SaveSettings(const std::wstring& directory, const Settings& settings);
std::wstring ResultText(const Result& result);
std::wstring BatchStatusText(const Batch& batch);
void LogEvent(const std::wstring& directory, const std::wstring& line) noexcept;

// Backup file name: <stem>_bak.prt, deduplicated with _bak-2, _bak-3 inside one round.
// Backups sit directly in the dated folder and a later round overwrites the same name, so each
// part keeps exactly one backup per day.
std::wstring BackupFileFor(const Part& part, const std::vector<std::wstring>& taken);
// Export target that cannot clash with a published backup: <stem>_bak~tmp-<pid>-<n>.prt.
// NX refuses to export onto an existing file, so every export starts on a fresh temp name and is
// renamed over the published backup only after it succeeded.
std::wstring TempExportFor(const std::wstring& file, unsigned attempt);
bool PublishExport(const std::wstring& temp, const std::wstring& final, std::wstring& keptTemp);
void ClearStaleTemps(const std::wstring& folder);

// Carries an unchanged part forward instead of exporting it again. The bytes already in
// <previousFolder>\<previousFile> are exactly what this round would produce, so they are hard-linked
// (or copied, when the backup root sits on another volume) into <folder> as <file>. Returns false
// when the earlier file is gone or cannot be linked, which simply means "export it again".
bool CarryForward(const std::wstring& previousFolder, const std::wstring& previousFile,
                  const std::wstring& folder, const std::wstring& file, std::wstring& note);

std::wstring EntryStatusText(const Entry& entry);

// <root>\<YYYY-MM-DD> with the folder created; no per-run subfolder any more.
DWORD PrepareBatch(const std::wstring& root, std::wstring& folder);
DWORD CommitBatch(const std::wstring& folder, const std::vector<Entry>& entries, Result& result);
// Deletes dated folders older than keepDays; only names shaped like YYYY-MM-DD are touched.
DWORD PruneFolders(const std::wstring& root, unsigned keepDays, unsigned& removed);

// Change detection: all parts clean and every on-disk stamp identical to the last batch.
bool Fingerprint(const Part& part, std::wstring& text);
bool SameAsLastBatch(const std::vector<Part>& parts, const LastState& last);
// The part's own state is exactly what the last round archived: clean, still on disk with the same
// stamp and size, and archived then. Such a part needs no export at all.
bool Carryable(const Part& part, const LastState& last, PartState& archived);
DWORD LoadState(const std::wstring& directory, LastState& state);
DWORD SaveState(const std::wstring& directory, LastState& state,
                const std::vector<Part>& parts, const std::vector<Entry>& entries);

}  // namespace nxbackup
#endif
