#include "backup_core.h"
#include "resource.h"
#include <shlobj.h>
#include <shellapi.h>
#include <memory>
#include <uf.h>
#include <uf_assem.h>
#include <uf_exit.h>
#include <uf_layer.h>
#include <uf_mb.h>
#include <uf_obj.h>
#include <uf_object_types.h>
#include <uf_part.h>
#include <uf_text.h>
#include <uf_ugopenint.h>
#include <uf_ui.h>

namespace {
using namespace nxbackup;
const wchar_t kWindowClass[] = L"NxPartBackup.Scheduler.v34";
// Separate, deliberately *not* message-only: Shell_NotifyIcon silently drops the tray icon (and the
// balloon that goes with it) when it is handed an HWND_MESSAGE window, so the notice needs its own
// hidden top-level window.
const wchar_t kNoticeClass[] = L"NxPartBackup.Notice.v34";
const UINT kPulseMessage = WM_APP + 17;
const DWORD kPulseInterval = 1000;
const UINT_PTR kDialogTimer = 1;

enum class Trigger { Automatic, Manual };
enum class WaitReason { None, SettingsOpen, NoNxWindow, ModalWindow, NxLocked, NoDisplayPart, NoticeShown };

struct WaitStatus {
    WaitStatus(WaitReason reason = WaitReason::None, int lock = 0) : reason(reason), lock(lock) {}
    WaitReason reason;
    int lock;
};

struct Scheduler {
    Scheduler() : module(NULL), window(NULL), timer(NULL), pulsePending(0),
                  ownerThread(GetCurrentThreadId()), due(0), lastPulse(GetTickCount64()),
                  sawPulse(false), inDialog(false), inRun(false), registered(false),
                  configError(0), timerError(0), trigger(Trigger::Automatic), deferUntil(0),
                  pollInterval(0), lastPoll(0), noticeWindow(NULL), noticeAdded(false),
                  noticeUntil(0) {}
    HMODULE module;
    HWND window;
    PTP_TIMER timer;
    volatile LONG pulsePending;
    DWORD ownerThread;
    ULONGLONG due, lastPulse;
    bool sawPulse, inDialog, inRun, registered;
    DWORD configError, timerError;
    std::wstring logDirectory, recentBatch;
    WaitStatus waiting;
    Settings settings;
    LastState lastState;
    Result last;
    Batch batch;
    Trigger trigger;
    // Do not start a round before this tick. Used to put a gap between exports so a long batch
    // does not turn into one continuous block of frozen UI.
    ULONGLONG deferUntil;
    // Backoff for the "waiting for the user" state: how often the scheduler re-checks, and when it
    // last did. Zero means "check on every pulse".
    ULONGLONG pollInterval;
    ULONGLONG lastPoll;
    // The notice window that carries the "backup starts in 3 seconds" balloon.
    HWND noticeWindow;
    bool noticeAdded;
    ULONGLONG noticeUntil;   // Tick the announced round may start at; 0 when nothing is announced.
};

class RunGuard {
public:
    explicit RunGuard(bool& flag) : flag_(flag) { flag_ = true; }
    ~RunGuard() { flag_ = false; }
private:
    bool& flag_;
};

Scheduler* g = NULL;

class UfScope {
public:
    UfScope() : owner_(UF_is_initialized() == 0), error_(owner_ ? UF_initialize() : 0) {}
    ~UfScope() { if (owner_ && !error_) UF_terminate(); }
    int Error() const { return error_; }
private:
    UfScope(const UfScope&);
    UfScope& operator=(const UfScope&);
    bool owner_;
    int error_;
};

class UfTextScope {
public:
    UfTextScope() : set_(NULL), previous_(UF_TEXT_LOCALE), utf8_(false), restore_(false) {
        HMODULE uf = GetModuleHandleW(L"libufun.dll");
        if (!uf) return;
        Ask ask = reinterpret_cast<Ask>(GetProcAddress(uf, "UF_TEXT_ask_text_mode"));
        set_ = reinterpret_cast<Set>(GetProcAddress(uf, "UF_TEXT_set_text_mode"));
        if (!ask || !set_) return;
        previous_ = ask();
        // Use the documented all-UTF8 mode where supported, without importing a newer NX symbol.
        const UF_TEXT_mode_t allUtf8 = static_cast<UF_TEXT_mode_t>(2);
        restore_ = previous_ != allUtf8 && set_(allUtf8) == 0;
        utf8_ = restore_ || previous_ == allUtf8;
    }
    ~UfTextScope() { if (restore_) set_(previous_); }
    UINT CodePage() const { return utf8_ ? CP_UTF8 : CP_ACP; }
private:
    typedef UF_TEXT_mode_t (__cdecl* Ask)(void);
    typedef int (__cdecl* Set)(UF_TEXT_mode_t);
    Set set_;
    UF_TEXT_mode_t previous_;
    bool utf8_, restore_;
};

std::string Encode(const std::wstring& text, UINT encoding) {
    if (text.empty()) return std::string();
    const int size = WideCharToMultiByte(encoding, 0, text.c_str(), static_cast<int>(text.size()), NULL, 0, NULL, NULL);
    if (size <= 0) return std::string();
    std::string out(static_cast<size_t>(size), '\0');
    if (!WideCharToMultiByte(encoding, 0, text.c_str(), static_cast<int>(text.size()), &out[0], size, NULL, NULL))
        return std::string();
    return out;
}

std::wstring WidePath(const char* path, UINT encoding) {
    const DWORD flags = encoding == CP_UTF8 ? MB_ERR_INVALID_CHARS : 0;
    const int size = MultiByteToWideChar(encoding, flags, path, -1, NULL, 0);
    if (size <= 1) return std::wstring();
    std::vector<wchar_t> text(static_cast<size_t>(size));
    if (!MultiByteToWideChar(encoding, flags, path, -1, &text[0], size)) return std::wstring();
    return std::wstring(&text[0], static_cast<size_t>(size - 1));
}

HWND NxParent() {
    HWND ui = static_cast<HWND>(UF_UI_get_default_parent());
    if (!ui || GetWindowThreadProcessId(ui, NULL) != GetCurrentThreadId()) return NULL;
    HWND root = GetAncestor(ui, GA_ROOT);
    return root ? root : ui;
}

// Everything NX's "Export Part" copies for its "all objects" choice.
//
// UF_OBJ_cycle_all visits every layer and every visibility state, so a blanked object or one on a
// switched-off layer is offered here like any other. Measured on NX 2606 (probe19): the export
// carries the blank flag and the layer of each object into the backup unchanged, so nothing is
// dropped for being hidden.
//
// Passing every tag from the cycle makes NX fail with "attempt to delete an object which is still
// referenced": the cycle also yields attributes, categories, views and the individual faces and
// edges of a body. Faces and edges come along with their body, so only whole objects are listed.
bool IsGeometryType(int type) {
    return type == UF_solid_type || type == UF_point_type || type == UF_line_type ||
           type == UF_circle_type || type == UF_conic_type || type == UF_spline_type ||
           type == UF_faceted_model_type;   // imported STL / JT bodies (type 139)
}

// Faces and edges of a solid are structure of a body that is already in the list. Adding them
// separately is what produced 580079 "still referenced" in the earlier probes.
bool IsBodyPart(int type, int subtype) {
    return (type == UF_solid_type && subtype != UF_solid_body_subtype) ||
           (type == UF_faceted_model_type && subtype != UF_faceted_model_normal_subtype &&
            subtype != UF_faceted_model_jt_body_subtype);
}

// UF_OBJ_cycle_all can also yield tags NX no longer considers alive (probe27 saw one whose body
// kind answered "EID does not exist"). Measured on NX 2606 (probe28/29), putting such a tag in the
// export list neither fails the call nor changes its contents: a deleted object has no geometry
// left to copy. They are still dropped, because offering NX an object it has already deleted is
// noise, and the object count in the manifest should mean "objects NX could actually export".
bool IsAlive(tag_t object) {
    return UF_OBJ_ask_status(object) == UF_OBJ_ALIVE;
}

// True when the object would not be seen in the graphics window: blanked, or sitting on a layer
// that is switched off. Used only for reporting; such objects are backed up like any other.
//
// The layer status is cached per part: asking NX for it once per object turned a 20 000-object
// part into 20 000 extra database calls, and the answer only depends on the layer number, of which
// there are at most 256. Only the layer numbers actually used are asked for, so a part that puts
// everything on a handful of layers pays a handful of calls.
struct LayerCache {
    LayerCache() {
        for (int i = 0; i < kSlots; ++i) { state[i] = -1; }   // -1 = not asked yet
    }
    enum { kSlots = UF_LAYER_MAX_LAYER + 1 };

    bool Off(int layer) {
        if (layer < UF_LAYER_MIN_LAYER || layer > UF_LAYER_MAX_LAYER) return false;
        if (state[layer] < 0) {
            int status = UF_LAYER_WORK_LAYER;
            state[layer] = UF_LAYER_ask_status(layer, &status) ? -2 : status;
        }
        return state[layer] == UF_LAYER_INACTIVE_LAYER;
    }
private:
    int state[kSlots];
};

bool IsHiddenOrOffLayer(tag_t object, LayerCache& layers) {
    UF_OBJ_disp_props_t props = {};
    if (UF_OBJ_ask_display_properties(object, &props)) return false;
    if (props.blank_status == UF_OBJ_BLANKED) return true;
    // Layer 0 and the reserved layers above 256 are never "switched off", they are structural.
    return layers.Off(props.layer);
}

State Snapshot(Trigger trigger, std::vector<Part>& parts, DWORD& error, WaitStatus& waiting) {
    UfScope uf;
    if (uf.Error()) { error = static_cast<DWORD>(uf.Error()); return NxQueryFailed; }
    UfTextScope text;
    if (trigger == Trigger::Automatic) {
        const HWND parent = NxParent();
        if (!parent) { waiting = WaitReason::NoNxWindow; return Ready; }
        if (!IsWindowEnabled(parent)) { waiting = WaitReason::ModalWindow; return Ready; }
        const int lock = UF_UI_ask_lock_status();
        if (lock != UF_UI_UNLOCK) { waiting = WaitStatus(WaitReason::NxLocked, lock); return Ready; }
    }
    // An explicit click is already in the NX menu callback. Our settings dialog owns the modal state.
    logical managed = false;
    int rc = UF_is_ugmanager_active(&managed);
    if (rc) { error = static_cast<DWORD>(rc); return NxQueryFailed; }
    if (managed) return ManagedMode;
    if (UF_PART_ask_display_part() == NULL_TAG) {
        // An automatic round just waits for the user to open something. A click deserves a plain
        // answer instead of a status line that never changes.
        if (trigger == Trigger::Manual) return NoParts;
        waiting = WaitReason::NoDisplayPart;
        return Ready;
    }
    const int count = UF_PART_ask_num_parts();
    if (count < 0) { error = ERROR_INVALID_DATA; return NxQueryFailed; }
    if (!count) return NoParts;
    parts.reserve(static_cast<size_t>(count));
    for (int i = 0; i < count; ++i) {
#if defined(MAX_FSPEC_BUFSIZE)
        char name[MAX_FSPEC_BUFSIZE] = {};
#else
        char name[MAX_FSPEC_SIZE + 1] = {};
#endif
        const tag_t tag = UF_PART_ask_nth_part(i);
        Part p;
        if (tag == NULL_TAG) p.queryError = ERROR_INVALID_DATA;
        else {
            p.tag = static_cast<unsigned>(tag);
            p.dirty = UF_PART_is_modified(tag) != 0;
            p.assembly = UF_ASSEM_ask_root_part_occ(tag) != NULL_TAG;
            p.queryError = UF_PART_ask_part_name(tag, name);
            name[sizeof(name) - 1] = '\0';
            if (!p.queryError && name[0]) {
                p.source = WidePath(name, text.CodePage());
                if (p.source.empty()) p.queryError = ERROR_NO_UNICODE_TRANSLATION;
                else {
                    p.unsaved = !IsNativePart(p.source);
                    // UF_OBJ_cycle_all returns nothing at all for a partially loaded part. Loading
                    // it behind the user's back could throw away in-memory edits, so the part is
                    // not touched; it is only flagged, and the result says plainly that a backup of
                    // it is incomplete instead of pretending the part has no geometry.
                    p.partial = UF_PART_is_loaded(name) == 2;
                }
            }
        }
        parts.push_back(p);
    }
    return Completed;
}

bool IdleNow(WaitStatus& waiting) {
    const HWND parent = NxParent();
    if (!parent) { waiting = WaitReason::NoNxWindow; return false; }
    if (!g->inDialog && !IsWindowEnabled(parent)) { waiting = WaitReason::ModalWindow; return false; }
    const int lock = UF_UI_ask_lock_status();
    if (lock != UF_UI_UNLOCK) { waiting = WaitStatus(WaitReason::NxLocked, lock); return false; }
    return true;
}

// How long before the first export the user is told that a round is about to start.
//
// v3.4 replaced an earlier attempt that held exports back until the desktop fell quiet. That was
// wrong in practice: someone working continuously in NX never "fell quiet", so the backup kept
// postponing itself, and when it finally ran the user had no idea why NX had gone stiff. A short,
// fixed warning is better in both directions — it is never late, and the round never waits.
#ifndef NXPARTBACKUP_NOTICE_MS
#define NXPARTBACKUP_NOTICE_MS 3000
#endif
const ULONGLONG kNoticeMs = NXPARTBACKUP_NOTICE_MS;

// Once parts are being written, keep them apart so a busy session gets breathing room between
// exports instead of a continuous stutter. This is not about waiting for the user: it just stops a
// long batch from becoming one uninterrupted freeze.
const ULONGLONG kBusyGapMs = 1500;
const ULONGLONG kManualGapMs = 200;

std::wstring LongPath(const std::wstring& path) {
    if (path.compare(0, 4, L"\\\\?\\") == 0) return path;
    return path.compare(0, 2, L"\\\\") == 0 ? L"\\\\?\\UNC\\" + path.substr(2) : L"\\\\?\\" + path;
}

// ---------------------------------------------------------------------------------------------
// The warning shown before a round starts.
//
// Two channels are used because neither one covers every Windows configuration on its own:
//
//   * a tray balloon (Shell_NotifyIcon + NIF_INFO), which is what the taskbar shows as a Windows
//     notification. It is the cheapest thing that looks like a real notification, needs no toast
//     registration, and works the same on Windows 7 through 11.
//   * the NX status bar / settings dialog, which always works even when balloons are switched off
//     by group policy or "quiet hours".
//
// A tray balloon needs a window that is not message-only, and the icon must carry a valid HICON or
// Explorer refuses the entry and the balloon never appears. Both are handled below; failure to show
// the balloon is not fatal, because the round still runs on schedule.
// ---------------------------------------------------------------------------------------------

const GUID kNoticeGuid = { 0x6f3c1a52, 0x8b47, 0x4d19, { 0x9c, 0x2e, 0x51, 0x7a, 0x04, 0xb8, 0x6d, 0x13 } };
const UINT kNoticeIconId = 1;
const UINT kNoticeMessage = WM_APP + 18;

bool RaiseBalloon(const std::wstring& title, const std::wstring& text) {
    if (!g || !g->noticeWindow) return false;
    NOTIFYICONDATAW data = {};
    data.cbSize = sizeof(data);
    data.hWnd = g->noticeWindow;
    data.uID = kNoticeIconId;
    // Without a callback message the icon is still accepted, but some shells ignore the whole
    // structure; a private message keeps it well-formed and gives us nothing to handle.
    data.uCallbackMessage = kNoticeMessage;
    data.uFlags = NIF_INFO | NIF_ICON | NIF_TIP | NIF_MESSAGE;
    data.dwInfoFlags = NIIF_INFO;
    data.uTimeout = static_cast<UINT>(kNoticeMs);
    // LoadIcon with a system icon always succeeds, unlike a resource this DLL does not carry.
    data.hIcon = LoadIconW(NULL, IDI_INFORMATION);
    lstrcpynW(data.szInfoTitle, title.c_str(), ARRAYSIZE(data.szInfoTitle));
    lstrcpynW(data.szInfo, text.c_str(), ARRAYSIZE(data.szInfo));
    lstrcpynW(data.szTip, title.c_str(), ARRAYSIZE(data.szTip));

    if (!g->noticeAdded) {
        // NIM_ADD first: NIF_INFO on an icon Explorer does not know about is silently ignored, so
        // the balloon can only be raised once the icon exists. NIM_SETVERSION must come *after* a
        // successful add — it configures an icon that is already registered, and calling it first
        // just returns FALSE and leaves the icon on the older protocol.
        NOTIFYICONDATAW add = {};
        add.cbSize = sizeof(add);
        add.hWnd = data.hWnd;
        add.uID = kNoticeIconId;
        add.uFlags = NIF_ICON | NIF_TIP | NIF_MESSAGE;
        add.uCallbackMessage = kNoticeMessage;
        add.hIcon = data.hIcon;
        lstrcpynW(add.szTip, title.c_str(), ARRAYSIZE(add.szTip));
        if (!Shell_NotifyIconW(NIM_ADD, &add)) {
            // The usual cause is an icon left behind by a session that crashed or was killed, and
            // Explorer still owns that slot. Replacing it is the only way to get a working icon
            // back; if even that fails the balloon stays down and the log records the round.
            Shell_NotifyIconW(NIM_DELETE, &add);
            if (!Shell_NotifyIconW(NIM_ADD, &add)) return false;
        }
        add.uVersion = NOTIFYICON_VERSION_4;
        Shell_NotifyIconW(NIM_SETVERSION, &add);
        g->noticeAdded = true;
    }
    return Shell_NotifyIconW(NIM_MODIFY, &data) != FALSE;
}

void DropBalloonIcon() {
    if (!g || !g->noticeAdded || !g->noticeWindow) return;
    NOTIFYICONDATAW data = {};
    data.cbSize = sizeof(data);
    data.hWnd = g->noticeWindow;
    data.uID = kNoticeIconId;
    Shell_NotifyIconW(NIM_DELETE, &data);
    g->noticeAdded = false;
}

// Raise the warning for the round that is about to run. Called once per round, before any export.
void Announce() {
    if (!g->batch.todo.empty()) {
        std::wstring text = L"将在 " + std::to_wstring(kNoticeMs / 1000) + L" 秒后开始备份已打开的图档（" +
                            std::to_wstring(g->batch.todo.size()) + L" 个需要导出）";
        const bool balloon = RaiseBalloon(L"NX 自动备份即将开始", text);
        // The log line is the warning that survives a disabled balloon (group policy, 专注助手,
        // 免打扰时段) and is the only trace left when someone asks why NX paused.
        LogEvent(g->logDirectory, L"[notice] " + text + (balloon ? L"" : L"（气泡通知被系统屏蔽）"));
        return;
    }
    std::wstring text = L"将在 " + std::to_wstring(kNoticeMs / 1000) + L" 秒后检查图档并备份";
    const bool balloon = RaiseBalloon(L"NX 自动备份即将开始", text);
    LogEvent(g->logDirectory, L"[notice] " + text + (balloon ? L"" : L"（气泡通知被系统屏蔽）"));
}

// True once the announced delay is over. Until then the round is held back, which is the whole
// point of announcing: the freeze that follows should never come as a surprise.
bool NoticeElapsed(WaitStatus& waiting) {
    if (!g->noticeUntil) return true;
    if (GetTickCount64() < g->noticeUntil) {
        waiting = WaitReason::NoticeShown;
        return false;
    }
    g->noticeUntil = 0;
    return true;
}

std::wstring FailText(int code) {
    if (!code) return std::wstring();
    char message[133] = {};
    if (UF_get_fail_message(code, message) == 0 && message[0]) {
        UfTextScope text;
        const std::wstring wide = WidePath(message, text.CodePage());
        if (!wide.empty()) return wide;
    }
    return L"NX 错误 " + std::to_wstring(code);
}

// One part per pass: exporting a large model blocks the NX thread, so the batch yields between parts.
void ExportPart(const Part& part, const std::wstring& file, Entry& entry) {
    entry = Entry();
    entry.source = part.source;
    entry.dirty = part.dirty;
    entry.assembly = part.assembly;
    if (part.queryError) { entry.status = ExportFailed; entry.note = L"无法读取图档名称"; entry.code = part.queryError; return; }
    if (part.tag == 0) { entry.status = ExportFailed; entry.note = L"图档标签无效"; return; }
    if (file.empty()) { entry.status = ExportFailed; entry.note = L"无法生成备份文件名"; return; }

    // Collect every real object in the part, whatever its visibility: UF_OBJ_cycle_all returns
    // objects on all layers and in every display state, so a blanked body or a body on a switched
    // off layer is listed here exactly like a visible one. Hidden content is counted separately
    // only so the manifest can show that the backup really carries it.
    //
    // The walk is the hot path of a round: on a large part it runs over tens of thousands of
    // objects, so it asks NX for as little as possible per object. The layer status (unchanged for
    // the whole part) is cached, and the aliveness check only runs for the tags that survive the
    // type filter and actually go into the export list.
    std::vector<tag_t> objects;
    unsigned hidden = 0;
    LayerCache layers;
    tag_t object = NULL_TAG;
    while ((object = UF_OBJ_cycle_all(static_cast<tag_t>(part.tag), object)) != NULL_TAG) {
        int type = 0, subtype = 0;
        if (UF_OBJ_ask_type_and_subtype(object, &type, &subtype)) continue;
        if (!IsGeometryType(type) || IsBodyPart(type, subtype)) continue;
        if (!IsAlive(object)) continue;
        objects.push_back(object);
        if (IsHiddenOrOffLayer(object, layers)) ++hidden;
    }
    entry.objects = static_cast<unsigned>(objects.size());
    entry.hidden = hidden;
    if (objects.empty()) {
        if (part.partial) {
            // NX cannot list the objects of a partially loaded part, so "nothing to export" here
            // would be a lie: it is an incomplete backup, not an empty part.
            entry.status = ExportFailed;
            entry.note = L"图档只加载了一部分，NX 无法读取其中的对象；请在 NX 中完全加载后再备份";
            return;
        }
        entry.status = part.assembly ? AssemblySkipped : NoGeometry;
        entry.note = part.assembly ? L"装配体自身没有几何，组件请分别备份" : L"图档中没有实体、片体或曲线";
        return;
    }

    const std::wstring destination = Join(g->batch.folder, file);
    // Every round overwrites the previous backup of the same part, and NX refuses to export onto an
    // existing file (640004). So the export goes to a fresh temp name in the same folder and only
    // replaces the published backup once NX reported success: a failed round never loses the good copy.
    std::wstring exportPath, exportWin;
    unsigned attempt = 1;
    for (; attempt <= 20; ++attempt) {
        exportPath = Join(g->batch.folder, TempExportFor(file, attempt));
        exportWin = LongPath(exportPath);
        if (GetFileAttributesW(exportWin.c_str()) == INVALID_FILE_ATTRIBUTES) break;
        exportPath.clear();
    }
    if (exportPath.empty()) { entry.status = ExportFailed; entry.note = L"无法生成临时导出文件名"; return; }

    UfTextScope text;
    const std::string encoded = Encode(exportPath, text.CodePage());
    if (encoded.empty()) { entry.status = ExportFailed; entry.note = L"备份路径无法编码"; return; }

    // NX writes the export through its own file layer; a plain path is required, not a \\?\ one.
    UF_PART_export_options_t options = {};
    options.new_part = TRUE;                                   // 部件规格：新的
    options.params_mode = UF_PART_maintain_all_params;         // 特征参数：保留所有参数
    options.expression_mode = UF_PART_copy_exp_deeply;         // 表达式：复制被引用项

    const tag_t displayBefore = UF_PART_ask_display_part();
    const tag_t workBefore = UF_ASSEM_ask_work_part();
    const ULONGLONG start = GetTickCount64();
    int rc = UF_PART_export_with_options(encoded.c_str(), static_cast<int>(objects.size()),
                                         &objects[0], &options);
    // NX answers some exports with a warning code instead of 0: the geometry was written, only a few
    // dependent objects (drafting views, datums without parameters) were left out. Counting that as
    // a failure threw away good backups, so only real errors fail the part.
    if (rc == UF_PART_warn_objects_not_copied) { entry.warning = rc; rc = 0; }

    if (rc) {
        // Antivirus and the indexer sometimes hold a freshly created name long enough for the export
        // to fail. Clearing it and trying a different temp name turns that into a success.
        DeleteFileW(exportWin.c_str());
        exportPath = Join(g->batch.folder, TempExportFor(file, attempt + 1));
        exportWin = LongPath(exportPath);
        DeleteFileW(exportWin.c_str());
        UfTextScope retryText;
        const std::string retryEncoded = Encode(exportPath, retryText.CodePage());
        if (!retryEncoded.empty())
            rc = UF_PART_export_with_options(retryEncoded.c_str(), static_cast<int>(objects.size()),
                                             &objects[0], &options);
        if (rc == UF_PART_warn_objects_not_copied) { entry.warning = rc; rc = 0; }
    }
    entry.elapsedMs = GetTickCount64() - start;
    entry.code = rc;

    // Export must not disturb what the user is looking at; restore only if NX actually moved it.
    if (displayBefore != NULL_TAG && UF_PART_ask_display_part() != displayBefore) {
        UF_PART_set_display_part(displayBefore);
        LogEvent(g->logDirectory, L"[export] 导出改变了显示部件，已切回");
    }
    if (workBefore != NULL_TAG && UF_ASSEM_ask_work_part() != workBefore) {
        UF_ASSEM_set_work_part(workBefore);
        LogEvent(g->logDirectory, L"[export] 导出改变了工作部件，已切回");
    }

    entry.file = file;
    if (rc == 0) {
        // Only now does the new export take the place of the previous backup of this part.
        std::wstring kept;
        if (!PublishExport(exportWin, LongPath(destination), kept)) {
            entry.status = ExportFailed;
            entry.note = L"导出成功但无法覆盖上一版备份（文件可能正被占用）：" + kept;
            entry.file.clear();
            return;
        }
        entry.status = part.assembly ? ExportedNoStructure : Exported;
        if (part.assembly) entry.note = L"只导出本部件自身几何，装配结构不含在内";
        if (entry.warning) {
            const std::wstring more = L"部分从属对象未能导出（NX 警告 " + std::to_wstring(entry.warning) + L"）";
            entry.note = entry.note.empty() ? more : entry.note + L"；" + more;
        }
        if (part.unsaved) entry.note = entry.note.empty() ? L"原图档尚未保存过" : entry.note + L"；原图档尚未保存过";
    } else {
        entry.status = ExportFailed;
        entry.note = FailText(rc);
        entry.file.clear();
        DeleteFileW(exportWin.c_str());
    }
}

void ScheduleNext() {
    g->due = g->settings.enabled ? GetTickCount64() + static_cast<ULONGLONG>(g->settings.minutes) * 60000 : 0;
    g->waiting = WaitStatus();
}

void SetError(State state, DWORD code) {
    g->last = Result();
    g->last.state = state;
    g->last.error = code;
}

std::wstring WaitText(const WaitStatus& waiting) {
    switch (waiting.reason) {
    case WaitReason::SettingsOpen: return L"等待关闭备份设置窗口";
    case WaitReason::NoNxWindow: return L"等待 NX 主窗口就绪";
    case WaitReason::ModalWindow: return L"等待 NX 的模态窗口关闭";
    case WaitReason::NxLocked: return L"等待 NX 解锁（状态 " + std::to_wstring(waiting.lock) + L"）";
    case WaitReason::NoDisplayPart: return L"等待打开一个显示部件";
    case WaitReason::NoticeShown: {
        const ULONGLONG now = GetTickCount64();
        const ULONGLONG left = g && g->noticeUntil > now ? (g->noticeUntil - now + 999) / 1000 : 0;
        return left ? L"已通知，约 " + std::to_wstring(left) + L" 秒后开始备份"
                    : L"已通知，即将开始备份";
    }
    default: return std::wstring();
    }
}

void SetWaiting(const WaitStatus& waiting) {
    if (waiting.reason == g->waiting.reason && waiting.lock == g->waiting.lock) return;
    g->waiting = waiting;
    if (waiting.reason != WaitReason::None) LogEvent(g->logDirectory, L"[auto] " + WaitText(waiting));
}

void FinishBatch() {
    Batch& batch = g->batch;
    const std::wstring folder = batch.folder;
    const std::wstring label = g->trigger == Trigger::Manual ? L"[manual] " : L"[auto] ";
    batch.active = false;
    ClearStaleTemps(folder);
    Result result;
    const DWORD error = CommitBatch(folder, batch.entries, result);
    g->last = result;
    if (!error) {
        g->recentBatch = result.folder;
        for (size_t i = 0; i < batch.entries.size(); ++i) {
            const Entry& e = batch.entries[i];
            LogEvent(g->logDirectory, label + EntryStatusText(e) + L"  " + e.source +
                     (e.file.empty() ? std::wstring() : L"  ->  " + e.file) +
                     (e.note.empty() ? std::wstring() : L"  (" + e.note + L")"));
        }
        LastState saved;
        saved.folder = result.folder;
        SaveState(g->logDirectory, saved, batch.parts, batch.entries);
        g->lastState = saved;
        if (g->settings.keepDays) {
            unsigned removed = 0;
            const DWORD pruneError = PruneFolders(g->settings.root, g->settings.keepDays, removed);
            g->last.prunedDays = removed;
            if (pruneError) LogEvent(g->logDirectory, L"[prune] 清理过期备份失败，Windows 错误 " + std::to_wstring(pruneError));
            else if (removed) LogEvent(g->logDirectory, L"[prune] 清理过期备份 " + std::to_wstring(removed) + L" 天（保留 " +
                                            std::to_wstring(g->settings.keepDays) + L" 天）");
        }
        LogEvent(g->logDirectory, label + ResultText(g->last) + L"  " + result.folder);
    } else {
        LogEvent(g->logDirectory, label + ResultText(result) + L"  " + folder);
    }
    batch.parts.clear();
    batch.files.clear();
    batch.entries.clear();
    batch.folder.clear();
    batch.index = 0;
    ScheduleNext();
}

void StartBatch(Trigger trigger) {
    std::vector<Part> parts;
    DWORD error = ERROR_SUCCESS;
    WaitStatus waiting;
    const State state = Snapshot(trigger, parts, error, waiting);
    if (state == Ready) { SetWaiting(waiting); return; }
    if (state != Completed) {
        SetError(state, error);
        ScheduleNext();
        LogEvent(g->logDirectory, ResultText(g->last));
        return;
    }
    if (trigger == Trigger::Automatic && SameAsLastBatch(parts, g->lastState)) {
        // Nothing was published, so the result keeps pointing at the batch it matched: the dialog
        // still opens the newest folder and the stamp does not move for an idle session.
        const Result previous = g->last;
        SetError(Unchanged, 0);
        g->last.folder = previous.folder.empty() ? g->lastState.folder : previous.folder;
        g->last.stamp = previous.stamp;
        ScheduleNext();
        LogEvent(g->logDirectory, L"[auto] 图档没有变化，跳过本轮（上一批次 " + g->lastState.folder + L"）");
        return;
    }
    std::wstring folder;
    error = PrepareBatch(g->settings.root, folder);
    if (error) {
        SetError(Failed, error);
        ScheduleNext();
        LogEvent(g->logDirectory, ResultText(g->last) + L"  " + g->settings.root);
        return;
    }
    Batch& batch = g->batch;
    batch = Batch();
    batch.active = true;
    batch.folder = folder;
    batch.parts.swap(parts);
    // Names are reserved once for the whole round. Letting a later part take over the name of an
    // earlier part that just failed would overwrite that part's good backup from the previous round.
    batch.files.reserve(batch.parts.size());
    for (size_t i = 0; i < batch.parts.size(); ++i) {
        const std::wstring name = BackupFileFor(batch.parts[i], batch.files);
        batch.files.push_back(name);
    }
    // Split the session into "already archived" and "must be exported". The first group costs a
    // link per part, not an export, which is what keeps a round cheap when one part changed out of
    // twenty. Everything here runs before the first export, so a round whose parts are all unchanged
    // finishes inside a single pulse without ever touching NX.
    batch.entries.resize(batch.parts.size());
    unsigned carried = 0;
    for (size_t i = 0; i < batch.parts.size(); ++i) {
        PartState archived;
        Entry& entry = batch.entries[i];
        entry.source = batch.parts[i].source;
        entry.dirty = batch.parts[i].dirty;
        entry.assembly = batch.parts[i].assembly;
        if (!Carryable(batch.parts[i], g->lastState, archived)) {
            batch.todo.push_back(i);
            continue;
        }
        std::wstring note;
        if (!CarryForward(g->lastState.folder, archived.file, folder, batch.files[i], note)) {
            // The earlier file vanished or cannot be linked here: export it after all rather than
            // quietly leaving the part out of this round. The reason goes to the log, because
            // ExportPart rebuilds the entry and a part that should have been cheap just became a
            // full export.
            LogEvent(g->logDirectory, L"[carry] " + batch.parts[i].source + L"  " + note);
            entry = Entry();
            entry.source = batch.parts[i].source;
            entry.dirty = batch.parts[i].dirty;
            entry.assembly = batch.parts[i].assembly;
            batch.todo.push_back(i);
            continue;
        }
        entry.status = Reused;
        entry.file = batch.files[i];
        entry.objects = archived.objects;
        entry.hidden = archived.hidden;
        entry.reused = true;
        entry.note = L"内容未变，沿用上一版备份";
        ++carried;
    }
    batch.started = GetTickCount64();
    g->trigger = trigger;
    g->waiting = WaitStatus();
    g->noticeUntil = 0;
    LogEvent(g->logDirectory, std::wstring(trigger == Trigger::Manual ? L"[manual] " : L"[auto] ") +
             L"开始导出 " + std::to_wstring(batch.todo.size()) + L"/" + std::to_wstring(batch.parts.size()) +
             L" 个图档（" + std::to_wstring(carried) + L" 个未变动直接沿用）-> " + folder);
    // A round with nothing to export finishes inside this very pulse; there is nothing to warn
    // about, so only a round that will actually run an export raises the notice. A manual click is
    // someone who just asked for this, so it is not announced either.
    if (trigger == Trigger::Automatic && !batch.todo.empty()) {
        Announce();
        g->noticeUntil = GetTickCount64() + kNoticeMs;
        // Publish the wait immediately: the next pulse is up to a second away, and the settings
        // dialog should say "已通知" the moment the balloon goes up, not one pulse later.
        SetWaiting(WaitStatus(WaitReason::NoticeShown));
    }
}

void AdvanceBatch() {
    Batch& batch = g->batch;
    if (batch.index < batch.todo.size()) {
        WaitStatus waiting;
        if (!IdleNow(waiting)) { SetWaiting(waiting); return; }
        // Hold the very first export until the announced warning has been on screen long enough.
        // Later parts are not announced again: the batch is already running and the user knows.
        if (batch.index == 0 && !NoticeElapsed(waiting)) { SetWaiting(waiting); return; }
        const size_t slot = batch.todo[batch.index];
        Entry entry;
        ExportPart(batch.parts[slot], batch.files[slot], entry);
        batch.entries[slot] = entry;
        ++batch.index;
        // Leave a gap before the next part. A long batch then hands the message loop back in clear
        // windows instead of freezing the UI for its whole length, so someone returning to the
        // machine mid-batch can still click something.
        g->deferUntil = GetTickCount64() +
                        (g->trigger == Trigger::Manual ? kManualGapMs : kBusyGapMs);
        if (batch.index < batch.todo.size()) return;
    }
    FinishBatch();
}

void RunManual() {
    if (g->inRun || g->batch.active) return;
    RunGuard running(g->inRun);
    StartBatch(Trigger::Manual);
}

void StartBatch(Trigger trigger);

// While a round is holding back (announced but not yet due, or NX is busy), there is nothing to do
// but look again in a moment. Asking NX for its lock status every second for minutes on end is pure
// overhead, so while the same wait repeats the checks back off; anything that changes resets it.
const ULONGLONG kSlowPollMs = 2000;

bool WaitingForUser() {
    return g->batch.active &&
           (g->waiting.reason == WaitReason::NoticeShown ||
            g->waiting.reason == WaitReason::NxLocked ||
            g->waiting.reason == WaitReason::ModalWindow);
}

bool PollDue() {
    if (!WaitingForUser()) { g->pollInterval = 0; return true; }
    if (!g->pollInterval) g->pollInterval = kPulseInterval;
    const ULONGLONG now = GetTickCount64();
    if (now - g->lastPoll < g->pollInterval) return false;
    g->lastPoll = now;
    if (g->pollInterval < kSlowPollMs) g->pollInterval *= 2;
    return true;
}

void Tick() {
    if (g->batch.active) {
        // Never skip a pulse that has real work queued: only the "still waiting" state backs off.
        if (!PollDue()) return;
        AdvanceBatch();
        return;
    }
    if (!g->settings.enabled || g->settings.root.empty() || GetTickCount64() < g->due) return;
    if (g->inDialog) { SetWaiting(WaitReason::SettingsOpen); return; }
    StartBatch(Trigger::Automatic);
}

LRESULT CALLBACK WindowProc(HWND hwnd, UINT message, WPARAM w, LPARAM l) {
    if (message == kPulseMessage) {
        if (g && g->window == hwnd) {
            if (!InterlockedExchange(&g->pulsePending, 0)) return 0;
            g->lastPulse = GetTickCount64();
            if (!g->inRun) {
                RunGuard running(g->inRun);
                try {
                    if (!g->sawPulse) {
                        g->sawPulse = true;
                        LogEvent(g->logDirectory, L"[scheduler] NX 界面线程已收到定时信号");
                    }
                    Tick();
                }
                catch (...) {
                    ScheduleNext();
                    SetError(Failed, ERROR_GEN_FAILURE);
                    LogEvent(g->logDirectory, L"[auto] 定时备份调度异常，本轮中止");
                    g->batch = Batch();
                }
            }
        }
        return 0;
    }
    return DefWindowProcW(hwnd, message, w, l);
}

VOID CALLBACK TimerPulse(PTP_CALLBACK_INSTANCE, PVOID context, PTP_TIMER) {
    Scheduler* state = static_cast<Scheduler*>(context);
    // Only the NX message loop dispatches the posted pulse; avoid nested sent-message dispatch.
    if (InterlockedCompareExchange(&state->pulsePending, 1, 0) == 0 &&
        !PostMessageW(state->window, kPulseMessage, 0, 0)) InterlockedExchange(&state->pulsePending, 0);
}

// A hidden top-level window for the tray icon. It has to be a real window: Explorer rejects a
// message-only window for Shell_NotifyIcon, which is why the scheduler's own HWND_MESSAGE window
// cannot be reused. WS_EX_TOOLWINDOW keeps it out of the taskbar and Alt+Tab.
LRESULT CALLBACK NoticeProc(HWND hwnd, UINT message, WPARAM w, LPARAM l) {
    return DefWindowProcW(hwnd, message, w, l);
}

DWORD CreateNoticeWindow(Scheduler& state) {
    WNDCLASSEXW wc = {};
    wc.cbSize = sizeof(wc);
    wc.lpfnWndProc = NoticeProc;
    wc.hInstance = state.module;
    wc.lpszClassName = kNoticeClass;
    if (!RegisterClassExW(&wc) && GetLastError() != ERROR_CLASS_ALREADY_EXISTS) return GetLastError();
    state.noticeWindow = CreateWindowExW(WS_EX_TOOLWINDOW, kNoticeClass, L"NX 自动备份", WS_POPUP,
                                         0, 0, 0, 0, NULL, NULL, state.module, NULL);
    return state.noticeWindow ? ERROR_SUCCESS : GetLastError();
}

DWORD CreateSchedulerTimer(Scheduler& state) {
    // The notice window is optional: if it cannot be created the round still runs, only the balloon
    // is missing, and the log line still records the warning.
    CreateNoticeWindow(state);
    WNDCLASSEXW wc = {};
    wc.cbSize = sizeof(wc);
    wc.lpfnWndProc = WindowProc;
    wc.hInstance = state.module;
    wc.lpszClassName = kWindowClass;
    if (!RegisterClassExW(&wc)) return GetLastError();
    state.window = CreateWindowExW(0, kWindowClass, NULL, 0, 0, 0, 0, 0, HWND_MESSAGE, NULL, state.module, NULL);
    if (state.window) {
        state.timer = CreateThreadpoolTimer(TimerPulse, &state, NULL);
        if (state.timer) return ERROR_SUCCESS;
    }
    const DWORD error = GetLastError();
    if (state.window) DestroyWindow(state.window);
    state.window = NULL;
    UnregisterClassW(kWindowClass, state.module);
    return error ? error : ERROR_GEN_FAILURE;
}

std::wstring SettingsText(const Settings& settings) {
    return std::wstring(settings.enabled ? L"自动备份启用" : L"自动备份关闭") + L"；间隔 " +
           std::to_wstring(settings.minutes) + L" 分钟；保留 " + std::to_wstring(settings.keepDays) +
           L" 天；目录 " + (settings.root.empty() ? L"未设置" : settings.root);
}

DWORD Start() {
    if (g) return GetCurrentThreadId() == g->ownerThread ? ERROR_SUCCESS : ERROR_INVALID_THREAD_ID;
    std::unique_ptr<Scheduler> state(new Scheduler);
    if (!GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                           kWindowClass, &state->module)) return GetLastError();
    state->logDirectory = SettingsDirectory();
    state->configError = LoadSettings(state->logDirectory, state->settings);
    LoadState(state->logDirectory, state->lastState);
    LogEvent(state->logDirectory, L"[startup] NX Part Backup 3.4 已启动（导出部件方式，每日一个文件夹、每图档保留最后一版）；" +
             SettingsText(state->settings));
    if (state->configError) LogEvent(state->logDirectory, L"[startup] 配置读取失败，Windows 错误 " + std::to_wstring(state->configError));
    state->timerError = CreateSchedulerTimer(*state);
    g = state.release();
    ScheduleNext();
    if (g->timer) {
        FILETIME relative;
        ULARGE_INTEGER delay;
        delay.QuadPart = static_cast<ULONGLONG>(-static_cast<LONGLONG>(kPulseInterval) * 10000);
        relative.dwLowDateTime = delay.LowPart;
        relative.dwHighDateTime = delay.HighPart;
        SetThreadpoolTimer(g->timer, &relative, kPulseInterval, 0);
    } else {
        LogEvent(g->logDirectory, L"[startup] 定时器启动失败，仍可使用立即备份。Windows 错误 " + std::to_wstring(g->timerError));
    }
    return ERROR_SUCCESS;
}

std::wstring ReadControl(HWND dialog, int id) {
    HWND control = GetDlgItem(dialog, id);
    const int count = GetWindowTextLengthW(control);
    std::vector<wchar_t> text(static_cast<size_t>(count) + 1, L'\0');
    GetWindowTextW(control, &text[0], count + 1);
    return std::wstring(&text[0]);
}

void ShowError(HWND owner, const std::wstring& message, DWORD code = 0) {
    std::wstring text(message);
    if (code) {
        wchar_t number[24];
        swprintf_s(number, 24, L"%lu", static_cast<unsigned long>(code));
        text += std::wstring(L"\n错误代码：") + number;
    }
    MessageBoxW(owner, text.c_str(), L"NX 自动备份", MB_OK | MB_ICONWARNING);
}

std::wstring ScheduleText() {
    if (g->timerError) return L"定时器不可用（错误 " + std::to_wstring(g->timerError) + L"）";
    if (g->batch.active) return BatchStatusText(g->batch);
    if (!g->settings.enabled) return L"自动备份已关闭";
    const ULONGLONG now = GetTickCount64();
    if (now - g->lastPulse > 6000) return L"NX 尚未收到定时信号，可先试「立即备份」";
    if (g->due <= now) {
        const std::wstring reason = WaitText(g->waiting);
        return reason.empty() ? L"定时备份到期，关闭设置后执行" : reason;
    }
    const ULONGLONG seconds = (g->due - now + 999) / 1000;
    return L"距下次备份约 " + std::to_wstring(seconds / 60) + L" 分 " + std::to_wstring(seconds % 60) + L" 秒";
}

void UpdateDialog(HWND dialog) {
    const std::wstring text = g->batch.active ? BatchStatusText(g->batch) :
        g->configError ? L"无法读取原配置（Windows 错误 " + std::to_wstring(g->configError) + L"）。" : ResultText(g->last);
    SetDlgItemTextW(dialog, IDC_SCHEDULE, ScheduleText().c_str());
    SetDlgItemTextW(dialog, IDC_STATUS, text.c_str());
    EnableWindow(GetDlgItem(dialog, IDC_RUN), !g->batch.active);
    EnableWindow(GetDlgItem(dialog, IDC_OPEN_LOG), !g->logDirectory.empty());
    EnableWindow(GetDlgItem(dialog, IDC_OPEN_BATCH), !g->recentBatch.empty());
}

bool ApplyDialog(HWND dialog, bool immediate) {
    Settings settings;
    settings.enabled = IsDlgButtonChecked(dialog, IDC_ENABLED) == BST_CHECKED;
    std::wstring root = ReadControl(dialog, IDC_ROOT);
    if (!ParseMinutes(ReadControl(dialog, IDC_MINUTES), settings.minutes)) {
        ShowError(dialog, L"间隔必须在 1 到 1440 分钟之间。");
        SetFocus(GetDlgItem(dialog, IDC_MINUTES));
        return false;
    }
    if (!ParseKeepDays(ReadControl(dialog, IDC_KEEP_DAYS), settings.keepDays)) {
        ShowError(dialog, L"保留天数必须在 1 到 3650 之间。\n备份根目录里超过这个天数的日期文件夹会被自动清理。");
        SetFocus(GetDlgItem(dialog, IDC_KEEP_DAYS));
        return false;
    }
    if (root.empty() ? (settings.enabled || immediate) : !AbsolutePath(root, settings.root)) {
        ShowError(dialog, L"请输入有效的绝对路径，例如 D:\\NX备份 或 \\\\服务器\\共享\\NX备份。");
        SetFocus(GetDlgItem(dialog, IDC_ROOT));
        return false;
    }
    const bool changed = g->configError || settings.enabled != g->settings.enabled ||
        settings.minutes != g->settings.minutes || settings.keepDays != g->settings.keepDays ||
        settings.root != g->settings.root;
    if (changed) {
        const DWORD error = SaveSettings(g->logDirectory, settings);
        if (error) {
            ShowError(dialog, L"无法保存备份设置。", error);
            return false;
        }
        g->settings = std::move(settings);
        g->configError = ERROR_SUCCESS;
        ScheduleNext();
        LogEvent(g->logDirectory, L"[settings] " + SettingsText(g->settings));
    }
    return true;
}

void Browse(HWND dialog) {
    BROWSEINFOW info = {};
    info.hwndOwner = dialog;
    info.lpszTitle = L"选择 NX 图档备份目录";
    info.ulFlags = BIF_RETURNONLYFSDIRS;
    LPITEMIDLIST item = SHBrowseForFolderW(&info);
    if (!item) return;
    wchar_t path[MAX_PATH] = {};
    if (SHGetPathFromIDListW(item, path)) SetDlgItemTextW(dialog, IDC_ROOT, path);
    CoTaskMemFree(item);
}

INT_PTR CALLBACK DialogProc(HWND dialog, UINT message, WPARAM w, LPARAM) {
    try {
        if (message == WM_INITDIALOG) {
            CheckDlgButton(dialog, IDC_ENABLED, g->settings.enabled ? BST_CHECKED : BST_UNCHECKED);
            SetDlgItemInt(dialog, IDC_MINUTES, g->settings.minutes, FALSE);
            SetDlgItemInt(dialog, IDC_KEEP_DAYS, g->settings.keepDays, FALSE);
            SetDlgItemTextW(dialog, IDC_ROOT, g->settings.root.c_str());
            SendDlgItemMessageW(dialog, IDC_MINUTES, EM_SETLIMITTEXT, 4, 0);
            SendDlgItemMessageW(dialog, IDC_KEEP_DAYS, EM_SETLIMITTEXT, 4, 0);
            SendDlgItemMessageW(dialog, IDC_ROOT, EM_SETLIMITTEXT, 32000, 0);
            UpdateDialog(dialog);
            SetTimer(dialog, kDialogTimer, 500, NULL);
            return TRUE;
        }
        if (message == WM_DESTROY) KillTimer(dialog, kDialogTimer);
        if (message == WM_TIMER && w == kDialogTimer) { UpdateDialog(dialog); return TRUE; }
        if (message == WM_COMMAND) {
            const int id = LOWORD(w);
            if (id == IDCANCEL) { EndDialog(dialog, IDCANCEL); return TRUE; }
            if (id == IDOK) {
                if (ApplyDialog(dialog, false)) EndDialog(dialog, IDOK);
                return TRUE;
            }
            if (id == IDC_RUN) {
                if (!g->inRun && ApplyDialog(dialog, true)) {
                    RunManual();
                    UpdateDialog(dialog);
                }
                return TRUE;
            }
            if (id == IDC_BROWSE) { Browse(dialog); return TRUE; }
            if (id == IDC_OPEN_LOG || id == IDC_OPEN_BATCH) {
                if (id == IDC_OPEN_BATCH && g->recentBatch.empty()) return TRUE;
                const std::wstring path = id == IDC_OPEN_LOG ? Join(g->logDirectory, L"backup.log") : g->recentBatch;
                if (GetFileAttributesW(path.c_str()) == INVALID_FILE_ATTRIBUTES ||
                    reinterpret_cast<INT_PTR>(ShellExecuteW(dialog, L"open", path.c_str(), NULL, NULL, SW_SHOWNORMAL)) <= 32)
                    ShowError(dialog, std::wstring(L"无法打开：\n") + path);
                return TRUE;
            }
        }
    } catch (...) {
        if (g) LogEvent(g->logDirectory, L"[settings] 备份窗口处理异常");
        EndDialog(dialog, IDCANCEL);
        return TRUE;
    }
    return FALSE;
}

void ShowSettings() {
    const DWORD error = Start();
    if (error) { ShowError(NULL, L"无法启动自动备份插件。", error); return; }
    if (g->inDialog) return;
    HWND parent = NULL;
    {
        UfScope uf;
        if (!uf.Error()) parent = NxParent();
        else SetError(NxQueryFailed, static_cast<DWORD>(uf.Error()));
    }
    if (!parent) {
        LogEvent(g->logDirectory, L"[settings] 无法取得当前 NX 主窗口");
        ShowError(NULL, L"无法取得当前 NX 主窗口。", g->last.state == NxQueryFailed ? g->last.error : 0);
        return;
    }
    RunGuard showing(g->inDialog);
    SetLastError(ERROR_SUCCESS);
    const INT_PTR code = DialogBoxParamW(g->module, MAKEINTRESOURCEW(IDD_NXBACKUP), parent, DialogProc, 0);
    const DWORD dialogError = GetLastError();
    if (code == -1) {
        LogEvent(g->logDirectory, L"[settings] 无法打开备份设置（错误 " + std::to_wstring(dialogError) + L"）");
        ShowError(parent, L"无法打开备份设置。", dialogError);
    }
}

UF_MB_cb_status_t MenuSettings(UF_MB_widget_t, UF_MB_data_t, UF_MB_activated_button_p_t) {
    try { ShowSettings(); } catch (...) { return UF_MB_CB_ERROR; }
    return UF_MB_CB_CONTINUE;
}

// Runs one round right away, without opening the settings window first.
UF_MB_cb_status_t MenuRunNow(UF_MB_widget_t, UF_MB_data_t, UF_MB_activated_button_p_t) {
    try {
        if (!g) return UF_MB_CB_ERROR;
        if (!g->settings.root.empty()) RunManual();
        else ShowSettings();  // Nothing configured yet: the settings window is the useful answer.
    } catch (...) {
        return UF_MB_CB_ERROR;
    }
    return UF_MB_CB_CONTINUE;
}

void RegisterMenu() {
    if (g->registered) return;
    UfScope uf;
    if (uf.Error()) {
        SetError(NxQueryFailed, static_cast<DWORD>(uf.Error()));
        LogEvent(g->logDirectory, L"[menu] " + ResultText(g->last));
        return;
    }
    static char settingsName[] = "NXPARTBK_OPEN_SETTINGS";
    static char runName[] = "NXPARTBK_RUN_NOW";
    static UF_MB_action_t actions[] = {
        { settingsName, { MenuSettings, NULL } },
        { runName, { MenuRunNow, NULL } },
        { NULL, { NULL, NULL } }
    };
    const int rc = UF_MB_add_actions(actions);
    g->registered = rc == 0;
    if (rc) {
        SetError(NxQueryFailed, static_cast<DWORD>(rc));
        LogEvent(g->logDirectory, L"[menu] 注册失败，NX 错误 " + std::to_wstring(rc));
    } else LogEvent(g->logDirectory, L"[menu] 备份设置与立即备份已注册");
}
}  // namespace

extern "C" DllExport void ufsta(char*, int* retcode, int) {
    DWORD error = ERROR_SUCCESS;
    try {
        error = Start();
        if (!error) RegisterMenu();
    } catch (...) { error = ERROR_GEN_FAILURE; }
    if (retcode) *retcode = static_cast<int>(error);
}

extern "C" DllExport void ufusr(char*, int* retcode, int) {
    int error = 0;
    try { ShowSettings(); } catch (...) { error = ERROR_GEN_FAILURE; }
    if (retcode) *retcode = error;
}

extern "C" DllExport int ufusr_ask_unload(void) { return UF_UNLOAD_UG_TERMINATE; }

extern "C" DllExport void ufusr_cleanup(void) {
    Scheduler* state = g;
    if (!state || GetCurrentThreadId() != state->ownerThread) return;
    // The tray icon belongs to this process; leaving it behind would make Explorer keep a dead
    // slot in the notification area until the next logon.
    DropBalloonIcon();
    g = NULL;
    if (state->timer) {
        SetThreadpoolTimer(state->timer, NULL, 0, 0);
        WaitForThreadpoolTimerCallbacks(state->timer, TRUE);
        CloseThreadpoolTimer(state->timer);
    }
    if (state->window) {
        DestroyWindow(state->window);
        UnregisterClassW(kWindowClass, state->module);
    }
    if (state->noticeWindow) {
        DestroyWindow(state->noticeWindow);
        UnregisterClassW(kNoticeClass, state->module);
    }
    if (state->batch.active && !state->batch.folder.empty())
        LogEvent(state->logDirectory, L"[batch] 退出时批次未完成，已导出的部分保留在 " + state->batch.folder);
    delete state;
}
