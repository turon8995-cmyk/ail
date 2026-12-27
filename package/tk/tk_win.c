/* AIL tk 包底层窗口库（Windows Win32，C） */
#include <windows.h>
#include <stdio.h>
#include <string.h>

#define TK_MAX_WINDOWS 32
#define TK_MAX_CONTROLS 256
#define TK_MAX_GRAPHICS 256
#define TK_MAX_OPTIONS 48
#define TK_MAX_BINDS 16

typedef void (*TkCallback)(const char *event, const char *signal_id,
                           int window_id, int control_id,
                           const char *name, const char *value);

static TkCallback g_cb = NULL;

typedef struct {
    int alive;
    int x, y, w, h;
    COLORREF color;
    int round;
    char name[128];
} TkGraphic;

typedef struct {
    int used;
    int id;
    int window_id;
    int type; /* 0 button, 1 input, 2 checkbox, 3 checkboxes, 4 label */
    char name[128];
    char text[256];
    int x, y, w, h;
    COLORREF color;
    int round;
    HWND hwnd; /* button / input / label native handle */
    HBRUSH bg_brush;
    int bind_count;
    char binds[TK_MAX_BINDS][128];
    int option_count;
    char option_text[TK_MAX_OPTIONS][128];
    char option_bind[TK_MAX_OPTIONS][128];
    HWND option_hwnd[TK_MAX_OPTIONS];
} TkControl;

typedef struct {
    int id;
    HWND hwnd;
    int alive;
    int visible;
    int x, y, w, h;
    COLORREF bg;
    HBRUSH bg_brush;
    int graphic_count;
    TkGraphic graphics[TK_MAX_GRAPHICS];
    int control_count;
    TkControl controls[TK_MAX_CONTROLS];
} TkWindow;

static TkWindow g_windows[TK_MAX_WINDOWS];

static wchar_t *utf8_to_wide(const char *s, wchar_t *buf, int cap) {
    if (!buf || cap <= 0) return buf;
    if (!s) { buf[0] = 0; return buf; }
    MultiByteToWideChar(CP_UTF8, 0, s, -1, buf, cap);
    buf[cap - 1] = 0;
    return buf;
}

static TkWindow *find_window(int id) {
    for (int i = 0; i < TK_MAX_WINDOWS; i++) {
        if (g_windows[i].id == id && g_windows[i].alive) return &g_windows[i];
    }
    return NULL;
}

static void set_bg_brush(TkWindow *w, COLORREF bg) {
    if (!w) return;
    w->bg = bg;
    if (w->bg_brush) DeleteObject(w->bg_brush);
    w->bg_brush = CreateSolidBrush(bg);
}

static TkControl *control_by_hwnd(TkWindow *w, HWND hwnd) {
    if (!w || !hwnd) return NULL;
    for (int i = 0; i < w->control_count; i++) {
        if (w->controls[i].used && w->controls[i].hwnd == hwnd) return &w->controls[i];
    }
    return NULL;
}

static TkWindow *window_by_hwnd(HWND hwnd) {
    for (int i = 0; i < TK_MAX_WINDOWS; i++) {
        if (g_windows[i].alive && g_windows[i].hwnd == hwnd) return &g_windows[i];
    }
    return NULL;
}

static TkControl *find_control(int id) {
    for (int wi = 0; wi < TK_MAX_WINDOWS; wi++) {
        if (!g_windows[wi].alive) continue;
        TkWindow *w = &g_windows[wi];
        for (int i = 0; i < w->control_count; i++) {
            if (w->controls[i].used && w->controls[i].id == id) return &w->controls[i];
        }
    }
    return NULL;
}

static void notify(const char *event, const char *signal_id, int win_id,
                   int ctrl_id, const char *name, const char *value) {
    if (g_cb) {
        g_cb(event ? event : "", signal_id ? signal_id : "", win_id,
              ctrl_id, name ? name : "", value ? value : "");
    }
}

static void paint_window(TkWindow *w, HDC hdc) {
    RECT rc;
    GetClientRect(w->hwnd, &rc);
    HBRUSH bg = CreateSolidBrush(w->bg);
    FillRect(hdc, &rc, bg);
    DeleteObject(bg);
    for (int i = 0; i < w->graphic_count; i++) {
        TkGraphic *g = &w->graphics[i];
        RECT gr;
        gr.left = g->x;
        gr.top = g->y;
        gr.right = g->x + g->w;
        gr.bottom = g->y + g->h;
        HBRUSH br = CreateSolidBrush(g->color);
        if (g->round) {
            HPEN pen = CreatePen(PS_SOLID, 1, g->color);
            HGDIOBJ oldb = SelectObject(hdc, br);
            HGDIOBJ oldp = SelectObject(hdc, pen);
            RoundRect(hdc, gr.left, gr.top, gr.right, gr.bottom, 12, 12);
            SelectObject(hdc, oldp);
            SelectObject(hdc, oldb);
            DeleteObject(pen);
        } else {
            FillRect(hdc, &gr, br);
        }
        DeleteObject(br);
    }
}

static void command_button(TkWindow *w, int ctrl_index) {
    if (ctrl_index < 0 || ctrl_index >= w->control_count) return;
    TkControl *c = &w->controls[ctrl_index];
    if (!c->used) return;
    char text[256];
    if (c->hwnd) {
        wchar_t wt[256];
        GetWindowTextW(c->hwnd, wt, 255);
        WideCharToMultiByte(CP_UTF8, 0, wt, -1, text, sizeof(text), NULL, NULL);
    } else {
        strncpy(text, c->text, sizeof(text) - 1);
        text[sizeof(text) - 1] = 0;
    }
    if (c->bind_count == 0) {
        notify("click", "", w->id, c->id, c->name, text);
    } else {
        for (int i = 0; i < c->bind_count; i++) {
            notify("click", c->binds[i], w->id, c->id, c->name, text);
        }
    }
}

static void command_option(TkWindow *w, int ctrl_index, int opt_index) {
    if (ctrl_index < 0 || ctrl_index >= w->control_count) return;
    TkControl *c = &w->controls[ctrl_index];
    if (!c->used || opt_index < 0 || opt_index >= c->option_count) return;
    HWND h = c->option_hwnd[opt_index];
    if (!h) return;
    LRESULT st = SendMessageW(h, BM_GETCHECK, 0, 0);
    if (st != BST_CHECKED) return;
    notify("options", c->option_bind[opt_index], w->id, c->id, c->name,
           c->option_text[opt_index]);
}

static LRESULT CALLBACK wnd_proc(HWND hwnd, UINT msg, WPARAM wParam, LPARAM lParam) {
    TkWindow *w = window_by_hwnd(hwnd);
    if (!w) return DefWindowProcW(hwnd, msg, wParam, lParam);
    switch (msg) {
    case WM_PAINT: {
        PAINTSTRUCT ps;
        HDC hdc = BeginPaint(hwnd, &ps);
        paint_window(w, hdc);
        EndPaint(hwnd, &ps);
        return 0;
    }
    case WM_ERASEBKGND:
        return 1;
    case WM_CTLCOLORSTATIC: {
        TkControl *lc = control_by_hwnd(w, (HWND)lParam);
        if (lc && lc->type == 4) {
            HDC hdc = (HDC)wParam;
            SetTextColor(hdc, lc->color);
            SetBkMode(hdc, OPAQUE);
            SetBkColor(hdc, w->bg);
            return (LRESULT)(w->bg_brush ? w->bg_brush : GetStockObject(WHITE_BRUSH));
        }
        break;
    }
    case WM_CTLCOLORBTN:
    case WM_CTLCOLOREDIT: {
        TkControl *cc = control_by_hwnd(w, (HWND)lParam);
        if (cc) {
            HDC hdc = (HDC)wParam;
            SetBkMode(hdc, OPAQUE);
            SetBkColor(hdc, cc->color);
            SetTextColor(hdc, RGB(0, 0, 0));
            return (LRESULT)(cc->bg_brush ? cc->bg_brush : (w->bg_brush ? w->bg_brush : GetStockObject(WHITE_BRUSH)));
        }
        break;
    }
    case WM_CLOSE:
        DestroyWindow(hwnd);
        return 0;
    case WM_DESTROY: {
        for (int i = 0; i < w->control_count; i++) {
            if (w->controls[i].bg_brush) {
                DeleteObject(w->controls[i].bg_brush);
                w->controls[i].bg_brush = NULL;
            }
        }
        w->alive = 0;
        w->visible = 0;
        w->hwnd = NULL;
        if (w->bg_brush) { DeleteObject(w->bg_brush); w->bg_brush = NULL; }
        int id = w->id;
        notify("close", "", id, 0, "", "");
        return 0;
    }
    case WM_COMMAND: {
        int id = LOWORD(wParam);
        int code = HIWORD(wParam);
        if (id >= 2000) {
            int idx = id - 2000;
            int ci = idx / 64;
            int oi = idx % 64;
            if (code == BN_CLICKED) command_option(w, ci, oi);
            return 0;
        }
        if (id >= 1000) {
            int ci = id - 1000;
            if (code == BN_CLICKED) command_button(w, ci);
            return 0;
        }
        break;
    }
    }
    return DefWindowProcW(hwnd, msg, wParam, lParam);
}

static void register_class(void) {
    static int done = 0;
    if (done) return;
    WNDCLASSW wc;
    memset(&wc, 0, sizeof(wc));
    wc.lpfnWndProc = wnd_proc;
    wc.hInstance = GetModuleHandleW(NULL);
    wc.lpszClassName = L"AilTkWindowClass";
    wc.hCursor = LoadCursor(NULL, IDC_ARROW);
    wc.hbrBackground = NULL;
    RegisterClassW(&wc);
    done = 1;
}

__declspec(dllexport) void tk_set_callback(TkCallback cb) {
    g_cb = cb;
}

__declspec(dllexport) int tk_window_create(int id, const char *title, int x, int y,
                                           int ww, int hh, unsigned long bg) {
    register_class();
    if (find_window(id)) return 1;
    int slot = -1;
    for (int i = 0; i < TK_MAX_WINDOWS; i++) {
        if (!g_windows[i].alive && !g_windows[i].hwnd) { slot = i; break; }
    }
    if (slot < 0) {
        for (int i = 0; i < TK_MAX_WINDOWS; i++) {
            if (!g_windows[i].alive) { slot = i; break; }
        }
    }
    if (slot < 0) return 0;
    TkWindow *w = &g_windows[slot];
    memset(w, 0, sizeof(*w));
    w->id = id;
    w->x = x; w->y = y; w->w = ww; w->h = hh;
    set_bg_brush(w, (COLORREF)bg);
    w->alive = 1;
    w->visible = 0;
    wchar_t wt[256];
    utf8_to_wide(title ? title : "AIL tk", wt, 256);
    w->hwnd = CreateWindowExW(0, L"AilTkWindowClass", wt,
                              WS_OVERLAPPEDWINDOW & ~WS_MAXIMIZEBOX,
                              x, y, ww, hh, NULL, NULL,
                              GetModuleHandleW(NULL), NULL);
    if (!w->hwnd) { w->alive = 0; return 0; }
    return 1;
}

__declspec(dllexport) void tk_window_show(int id) {
    TkWindow *w = find_window(id);
    if (!w) return;
    ShowWindow(w->hwnd, SW_SHOW);
    UpdateWindow(w->hwnd);
    w->visible = 1;
}

__declspec(dllexport) void tk_window_hide(int id) {
    TkWindow *w = find_window(id);
    if (!w) return;
    ShowWindow(w->hwnd, SW_HIDE);
    w->visible = 0;
}

__declspec(dllexport) void tk_window_move(int id, int x, int y) {
    TkWindow *w = find_window(id);
    if (!w) return;
    w->x = x; w->y = y;
    SetWindowPos(w->hwnd, NULL, x, y, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE);
}

__declspec(dllexport) void tk_window_set_client_size(int id, int cw, int ch) {
    TkWindow *w = find_window(id);
    if (!w || !w->hwnd) return;
    RECT rc;
    rc.left = 0;
    rc.top = 0;
    rc.right = cw;
    rc.bottom = ch;
    DWORD style = (DWORD)GetWindowLongPtrW(w->hwnd, GWL_STYLE);
    DWORD ex = (DWORD)GetWindowLongPtrW(w->hwnd, GWL_EXSTYLE);
    AdjustWindowRectEx(&rc, style, FALSE, ex);
    int ow = rc.right - rc.left;
    int oh = rc.bottom - rc.top;
    SetWindowPos(w->hwnd, NULL, 0, 0, ow, oh,
                 SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE);
    w->w = cw;
    w->h = ch;
}

__declspec(dllexport) int tk_window_alive(int id) {
    return find_window(id) != NULL;
}

__declspec(dllexport) int tk_window_visible(int id) {
    TkWindow *w = find_window(id);
    return w && w->visible;
}

__declspec(dllexport) void tk_window_set_bg(int id, unsigned long bg) {
    TkWindow *w = find_window(id);
    if (!w) return;
    set_bg_brush(w, (COLORREF)bg);
    InvalidateRect(w->hwnd, NULL, TRUE);
}

__declspec(dllexport) void tk_window_close(int id) {
    TkWindow *w = find_window(id);
    if (!w) return;
    SendMessageW(w->hwnd, WM_CLOSE, 0, 0);
}

__declspec(dllexport) void tk_window_destroy_all(void) {
    for (int i = 0; i < TK_MAX_WINDOWS; i++) {
        if (g_windows[i].alive && g_windows[i].hwnd) {
            DestroyWindow(g_windows[i].hwnd);
        }
    }
}

__declspec(dllexport) int tk_any_alive(void) {
    for (int i = 0; i < TK_MAX_WINDOWS; i++) {
        if (g_windows[i].alive) return 1;
    }
    return 0;
}

__declspec(dllexport) int tk_graphic_add(int win_id, const char *name,
                                         int x, int y, int ww, int hh,
                                         unsigned long color, int round) {
    TkWindow *w = find_window(win_id);
    if (!w || w->graphic_count >= TK_MAX_GRAPHICS) return 0;
    TkGraphic *g = &w->graphics[w->graphic_count++];
    memset(g, 0, sizeof(*g));
    strncpy(g->name, name ? name : "", sizeof(g->name) - 1);
    g->x = x; g->y = y; g->w = ww; g->h = hh;
    g->color = (COLORREF)color;
    g->round = round;
    return 1;
}

__declspec(dllexport) int tk_control_create(int win_id, int type, const char *name,
                                            const char *text, int x, int y,
                                            int ww, int hh, unsigned long color,
                                            int round) {
    TkWindow *w = find_window(win_id);
    if (!w) return 0;
    int ci = -1;
    for (int i = 0; i < TK_MAX_CONTROLS; i++) {
        if (!w->controls[i].used) { ci = i; break; }
    }
    if (ci < 0) return 0;
    TkControl *c = &w->controls[ci];
    memset(c, 0, sizeof(*c));
    c->used = 1;
    c->id = win_id * 1000 + ci + 1;
    c->window_id = win_id;
    c->type = type;
    strncpy(c->name, name ? name : "", sizeof(c->name) - 1);
    strncpy(c->text, text ? text : "", sizeof(c->text) - 1);
    c->x = x; c->y = y; c->w = ww; c->h = hh;
    c->color = (COLORREF)color;
    c->round = round;
    c->bg_brush = CreateSolidBrush((COLORREF)color);
    w->control_count = ci + 1;
    if (type == 0 || type == 1 || type == 4) {
        wchar_t wt[256];
        utf8_to_wide(c->text, wt, 256);
        const wchar_t *cls = (type == 0) ? L"BUTTON" : (type == 1 ? L"EDIT" : L"STATIC");
        DWORD style = WS_CHILD | WS_VISIBLE;
        if (type == 0) style |= BS_PUSHBUTTON;
        else if (type == 1) style |= ES_AUTOHSCROLL | WS_BORDER;
        else style |= SS_LEFT;
        HWND h = CreateWindowExW(type == 1 ? WS_EX_CLIENTEDGE : 0, cls, wt,
                                 style, x, y, ww, hh, w->hwnd,
                                 (HMENU)(INT_PTR)(1000 + ci),
                                 GetModuleHandleW(NULL), NULL);
        c->hwnd = h;
    }
    return c->id;
}

static int ci_of(TkWindow *w, TkControl *c) {
    return (int)(c - w->controls);
}

__declspec(dllexport) int tk_control_add_bind(int control_id, const char *bind) {
    TkControl *c = find_control(control_id);
    if (!c || c->bind_count >= TK_MAX_BINDS) return 0;
    strncpy(c->binds[c->bind_count], bind ? bind : "", 127);
    c->binds[c->bind_count][127] = 0;
    c->bind_count++;
    return 1;
}

__declspec(dllexport) int tk_option_add(int control_id, const char *text, const char *bind) {
    TkControl *c = find_control(control_id);
    if (!c) return 0;
    int oi = c->option_count;
    if (oi >= TK_MAX_OPTIONS || oi >= 64) return 0;
    TkWindow *w = find_window(c->window_id);
    if (!w) return 0;
    strncpy(c->option_text[oi], text ? text : "", 127);
    c->option_text[oi][127] = 0;
    strncpy(c->option_bind[oi], bind ? bind : "", 127);
    c->option_bind[oi][127] = 0;
    wchar_t wt[256];
    utf8_to_wide(c->option_text[oi], wt, 256);
    int row_h = 26;
    int oy = c->y + oi * row_h;
    int ow = c->w > 0 ? c->w : 140;
    DWORD style = WS_CHILD | WS_VISIBLE;
    if (c->type == 2) {
        style |= BS_AUTORADIOBUTTON;
        if (oi == 0) style |= WS_GROUP;
    } else {
        style |= BS_AUTOCHECKBOX;
    }
    c->option_hwnd[oi] = CreateWindowExW(0, L"BUTTON", wt, style,
                                         c->x, oy, ow, row_h, w->hwnd,
                                         (HMENU)(INT_PTR)(2000 + ci_of(w, c) * 64 + oi),
                                         GetModuleHandleW(NULL), NULL);
    c->option_count++;
    return 1;
}

__declspec(dllexport) void tk_control_set_value(int control_id, const char *value) {
    TkControl *c = find_control(control_id);
    if (!c) return;
    if (c->type == 0 || c->type == 1 || c->type == 4) {
        if (c->hwnd) {
            wchar_t wt[256];
            utf8_to_wide(value ? value : "", wt, 256);
            SetWindowTextW(c->hwnd, wt);
        }
        strncpy(c->text, value ? value : "", sizeof(c->text) - 1);
        c->text[sizeof(c->text) - 1] = 0;
    }
}

__declspec(dllexport) void tk_control_set_pos(int control_id, int x, int y) {
    TkControl *c = find_control(control_id);
    if (!c) return;
    TkWindow *w = find_window(c->window_id);
    c->x = x; c->y = y;
    if (c->hwnd) MoveWindow(c->hwnd, x, y, c->w, c->h, TRUE);
    if (w) {
        for (int i = 0; i < c->option_count; i++) {
            HWND oh = c->option_hwnd[i];
            if (oh) MoveWindow(oh, x, y + i * 26, c->w > 0 ? c->w : 140, 26, TRUE);
        }
    }
}

__declspec(dllexport) void tk_control_set_size(int control_id, int ww, int hh) {
    TkControl *c = find_control(control_id);
    if (!c) return;
    c->w = ww; c->h = hh;
    if (c->hwnd) MoveWindow(c->hwnd, c->x, c->y, ww, hh, TRUE);
    for (int i = 0; i < c->option_count; i++) {
        HWND oh = c->option_hwnd[i];
        if (oh) MoveWindow(oh, c->x, c->y + i * 26, ww > 0 ? ww : 140, 26, TRUE);
    }
}

__declspec(dllexport) void tk_control_set_color(int control_id, unsigned long color) {
    TkControl *c = find_control(control_id);
    if (!c) return;
    c->color = (COLORREF)color;
    if (c->bg_brush) DeleteObject(c->bg_brush);
    c->bg_brush = CreateSolidBrush((COLORREF)color);
    if (c->hwnd) InvalidateRect(c->hwnd, NULL, TRUE);
    for (int i = 0; i < c->option_count; i++) {
        if (c->option_hwnd[i]) InvalidateRect(c->option_hwnd[i], NULL, TRUE);
    }
}

__declspec(dllexport) void tk_control_set_round(int control_id, int round) {
    TkControl *c = find_control(control_id);
    if (!c) return;
    c->round = round;
    if (c->hwnd) InvalidateRect(c->hwnd, NULL, TRUE);
}

__declspec(dllexport) void tk_control_set_name(int control_id, const char *name) {
    TkControl *c = find_control(control_id);
    if (!c) return;
    strncpy(c->name, name ? name : "", sizeof(c->name) - 1);
    c->name[sizeof(c->name) - 1] = 0;
}

__declspec(dllexport) void tk_control_clear_binds(int control_id) {
    TkControl *c = find_control(control_id);
    if (c) c->bind_count = 0;
}

__declspec(dllexport) int tk_control_get_text(int control_id, char *buf, int buflen) {
    TkControl *c = find_control(control_id);
    if (!c || !buf || buflen <= 0) return 0;
    buf[0] = 0;
    if (c->hwnd && (c->type == 0 || c->type == 1 || c->type == 4)) {
        wchar_t wt[512];
        GetWindowTextW(c->hwnd, wt, 511);
        WideCharToMultiByte(CP_UTF8, 0, wt, -1, buf, buflen, NULL, NULL);
        buf[buflen - 1] = 0;
    } else {
        strncpy(buf, c->text, buflen - 1);
        buf[buflen - 1] = 0;
    }
    return 1;
}

__declspec(dllexport) int tk_option_get(int control_id, int index) {
    TkControl *c = find_control(control_id);
    if (!c || index < 0 || index >= c->option_count) return 0;
    HWND h = c->option_hwnd[index];
    if (!h) return 0;
    return SendMessageW(h, BM_GETCHECK, 0, 0) == BST_CHECKED ? 1 : 0;
}

__declspec(dllexport) int tk_option_count(int control_id) {
    TkControl *c = find_control(control_id);
    return c ? c->option_count : 0;
}

__declspec(dllexport) void tk_option_set(int control_id, int index, int checked) {
    TkControl *c = find_control(control_id);
    if (!c || index < 0 || index >= c->option_count) return;
    HWND h = c->option_hwnd[index];
    if (h) SendMessageW(h, BM_SETCHECK, checked ? BST_CHECKED : BST_UNCHECKED, 0);
}

__declspec(dllexport) void tk_pump(void) {
    MSG msg;
    while (PeekMessageW(&msg, NULL, 0, 0, PM_REMOVE)) {
        TranslateMessage(&msg);
        DispatchMessageW(&msg);
    }
}

__declspec(dllexport) void tk_sleep(int ms) {
    Sleep(ms);
}
