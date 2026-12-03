// Standalone check of the exact balloon code path the plug-in uses.
//
// Existence proof, not a unit test: the question is whether Shell_NotifyIcon accepts the icon and
// whether Explorer reports the balloon as shown on this Windows build. Both answers come from the
// shell itself, so nothing here can be faked by the test harness.
#include <windows.h>
#include <shellapi.h>
#include <cstdio>

static const wchar_t kClass[] = L"NxPartBackup.NoticeProbe";
static const UINT kIconId = 1;
static const UINT kCallback = WM_APP + 18;

static LRESULT CALLBACK Proc(HWND hwnd, UINT message, WPARAM w, LPARAM l) {
    return DefWindowProcW(hwnd, message, w, l);
}

int main() {
    SetConsoleOutputCP(CP_UTF8);

    HINSTANCE instance = GetModuleHandleW(NULL);
    WNDCLASSEXW wc = {};
    wc.cbSize = sizeof(wc);
    wc.lpfnWndProc = Proc;
    wc.hInstance = instance;
    wc.lpszClassName = kClass;
    if (!RegisterClassExW(&wc) && GetLastError() != ERROR_CLASS_ALREADY_EXISTS) {
        std::printf("FAIL RegisterClassExW error=%lu\n", GetLastError());
        return 1;
    }
    std::printf("RegisterClassExW ok\n");

    HWND window = CreateWindowExW(WS_EX_TOOLWINDOW, kClass, L"NX 自动备份", WS_POPUP,
                                  0, 0, 0, 0, NULL, NULL, instance, NULL);
    if (!window) {
        std::printf("FAIL CreateWindowExW error=%lu (a hidden top-level window is required by "
                    "Shell_NotifyIcon)\n", GetLastError());
        return 1;
    }
    std::printf("CreateWindowExW ok hwnd=%p\n", window);

    // IDI_INFORMATION is a MAKEINTRESOURCE pseudo-pointer; the wide entry point wants it spelled out.
    const HICON icon = LoadIconW(NULL, MAKEINTRESOURCEW(32516));
    std::printf("LoadIconW ok hicon=%p\n", icon);

    NOTIFYICONDATAW add = {};
    add.cbSize = sizeof(add);
    add.hWnd = window;
    add.uID = kIconId;
    add.uFlags = NIF_ICON | NIF_TIP | NIF_MESSAGE;
    add.uCallbackMessage = kCallback;
    add.hIcon = icon;
    lstrcpynW(add.szTip, L"NX 自动备份", ARRAYSIZE(add.szTip));
    BOOL added = Shell_NotifyIconW(NIM_ADD, &add);
    std::printf("NIM_ADD -> %d (error=%lu)\n", added, added ? 0 : GetLastError());
    if (!added) return 1;

    add.uVersion = NOTIFYICON_VERSION_4;
    std::printf("NIM_SETVERSION -> %d\n", Shell_NotifyIconW(NIM_SETVERSION, &add));

    NOTIFYICONDATAW info = {};
    info.cbSize = sizeof(info);
    info.hWnd = window;
    info.uID = kIconId;
    info.uCallbackMessage = kCallback;
    info.uFlags = NIF_INFO | NIF_ICON | NIF_TIP | NIF_MESSAGE;
    info.dwInfoFlags = NIIF_INFO;
    info.uTimeout = 3000;
    info.hIcon = icon;
    lstrcpynW(info.szInfoTitle, L"NX 自动备份即将开始", ARRAYSIZE(info.szInfoTitle));
    lstrcpynW(info.szInfo, L"将在 3 秒后开始备份已打开的图档", ARRAYSIZE(info.szInfo));
    lstrcpynW(info.szTip, L"NX 自动备份", ARRAYSIZE(info.szTip));
    const BOOL shown = Shell_NotifyIconW(NIM_MODIFY, &info);
    std::printf("NIM_MODIFY(baloon) -> %d (error=%lu)\n", shown, shown ? 0 : GetLastError());

    // Let the shell animate it in before tearing it down, so the balloon is actually visible.
    Sleep(1200);

    Shell_NotifyIconW(NIM_DELETE, &add);
    std::printf("NIM_DELETE ok\n");
    DestroyWindow(window);
    UnregisterClassW(kClass, instance);

    std::printf("RESULT %s\n", shown ? "BALLOON_ACCEPTED" : "BALLOON_REFUSED");
    return shown ? 0 : 2;
}
