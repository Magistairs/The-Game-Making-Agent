"""The Windows backend of the tgma tray icon: draws what tray.py decides.

An icon in the notification area (Shell_NotifyIconW) with a popup menu, balloon
notifications and a hidden window that receives its messages, through ctypes only: nothing
to install beyond Python.

tray.py hands this backend plain data (a view: pixels, hover text, menu entries) and gets
the clicks back. Nothing here reads the project or decides what a click does.

This file loads on every system: the structures and the functions that fill them use no
Windows library, and the libraries (user32, shell32, gdi32, kernel32) are opened only when
the icon starts. One tray per project: the icon holds the mutex of tray_mutex.py.
"""
import kit

import collections
import ctypes
import os
import sys

import tray_mutex

ON_WINDOWS = os.name == 'nt'
# Fixed-size types, so that a structure has the same fields on every system.
DWORD = ctypes.c_uint32
UINT = ctypes.c_uint32
LONG = ctypes.c_int32
WORD = ctypes.c_uint16
HANDLE = ctypes.c_void_p
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
LRESULT = ctypes.c_ssize_t

WM_NULL = 0x0000
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_TIMER = 0x0113
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_MBUTTONUP = 0x0208
WM_CONTEXTMENU = 0x007B
WM_APP = 0x8000
WM_TRAY = WM_APP + 1  # the icon's callback message: lParam is the mouse message
WM_POSTED = WM_APP + 2  # functions wait in the queue of post()

NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 0x1, 0x2, 0x4, 0x10
NIIF_INFO, NIIF_WARNING = 0x1, 0x2
TIP_MAX, INFO_MAX, INFO_TITLE_MAX = 127, 255, 63  # characters, without the final zero

MF_STRING, MF_GRAYED, MF_POPUP, MF_SEPARATOR = 0x0, 0x1, 0x10, 0x800
MIIM_BITMAP = 0x80
TPM_RIGHTBUTTON, TPM_NONOTIFY, TPM_RETURNCMD = 0x2, 0x80, 0x100
MB_OK, MB_YESNO = 0x0, 0x4
MB_ICONQUESTION, MB_ICONWARNING = 0x20, 0x30
MB_SETFOREGROUND, MB_TOPMOST = 0x10000, 0x40000
IDYES = 6
SM_CXSMICON = 49
ERROR_ALREADY_EXISTS = 183
ICON_ID = 1
TIMER_ID = 1
CLASS_NAME = 'tgma-tray'
EMPTY_VIEW = {'pixmaps': [], 'dots': {}, 'hover': 'tgma', 'menu': [], 'color': 'gray', 'badge': ''}


class TrayUnavailable(Exception):
    """This system cannot show the icon: the message says why."""


class GUID(ctypes.Structure):
    _fields_ = [('Data1', ctypes.c_uint32), ('Data2', ctypes.c_uint16), ('Data3', ctypes.c_uint16),
                ('Data4', ctypes.c_ubyte * 8)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [('cbSize', DWORD), ('hWnd', HANDLE), ('uID', UINT), ('uFlags', UINT),
                ('uCallbackMessage', UINT), ('hIcon', HANDLE), ('szTip', ctypes.c_wchar * 128),
                ('dwState', DWORD), ('dwStateMask', DWORD), ('szInfo', ctypes.c_wchar * 256),
                ('uVersion', UINT), ('szInfoTitle', ctypes.c_wchar * 64), ('dwInfoFlags', DWORD),
                ('guidItem', GUID), ('hBalloonIcon', HANDLE)]


class WNDCLASSW(ctypes.Structure):
    # lpfnWndProc is a plain pointer here: the callback type exists only on Windows.
    _fields_ = [('style', UINT), ('lpfnWndProc', ctypes.c_void_p), ('cbClsExtra', ctypes.c_int32),
                ('cbWndExtra', ctypes.c_int32), ('hInstance', HANDLE), ('hIcon', HANDLE), ('hCursor', HANDLE),
                ('hbrBackground', HANDLE), ('lpszMenuName', ctypes.c_wchar_p), ('lpszClassName', ctypes.c_wchar_p)]


class POINT(ctypes.Structure):
    _fields_ = [('x', LONG), ('y', LONG)]


class MSG(ctypes.Structure):
    _fields_ = [('hwnd', HANDLE), ('message', UINT), ('wParam', WPARAM), ('lParam', LPARAM),
                ('time', DWORD), ('pt', POINT), ('lPrivate', DWORD)]


class ICONINFO(ctypes.Structure):
    _fields_ = [('fIcon', ctypes.c_int32), ('xHotspot', DWORD), ('yHotspot', DWORD),
                ('hbmMask', HANDLE), ('hbmColor', HANDLE)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [('biSize', DWORD), ('biWidth', LONG), ('biHeight', LONG), ('biPlanes', WORD),
                ('biBitCount', WORD), ('biCompression', DWORD), ('biSizeImage', DWORD),
                ('biXPelsPerMeter', LONG), ('biYPelsPerMeter', LONG), ('biClrUsed', DWORD),
                ('biClrImportant', DWORD)]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [('bmiHeader', BITMAPINFOHEADER), ('bmiColors', DWORD * 1)]


class MENUITEMINFOW(ctypes.Structure):
    _fields_ = [('cbSize', UINT), ('fMask', UINT), ('fType', UINT), ('fState', UINT), ('wID', UINT),
                ('hSubMenu', HANDLE), ('hbmpChecked', HANDLE), ('hbmpUnchecked', HANDLE),
                ('dwItemData', ctypes.c_size_t), ('dwTypeData', ctypes.c_wchar_p), ('cch', UINT),
                ('hbmpItem', HANDLE)]


# ---------------------------------------------------------------- what the structures hold (no Windows call)

def limit(text, max):
    """A text of at most 'max' characters: Windows cuts a longer one without a sign."""
    text = '' if text is None else str(text)
    if len(text) <= max:
        return text
    return text[:max - 3] + '...'


def notify_data(window, icon=None, tip=None):
    """The NOTIFYICONDATAW of the icon of 'window': with an icon handle and a hover text when
    they are given, and always the callback message."""
    data = NOTIFYICONDATAW()
    data.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
    data.hWnd = window
    data.uID = ICON_ID
    data.uFlags = NIF_MESSAGE
    data.uCallbackMessage = WM_TRAY
    if icon:
        data.uFlags |= NIF_ICON
        data.hIcon = icon
    if tip is not None:
        data.uFlags |= NIF_TIP
        data.szTip = limit(tip, TIP_MAX)
    return data


def balloon_data(window, summary, body, urgent):
    """The NOTIFYICONDATAW that shows a balloon notification. Windows shows none without a
    text: a notification with no body shows its summary under the title 'tgma'."""
    data = NOTIFYICONDATAW()
    data.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
    data.hWnd = window
    data.uID = ICON_ID
    data.uFlags = NIF_INFO
    if body:
        data.szInfoTitle = limit(summary, INFO_TITLE_MAX)
        data.szInfo = limit(body, INFO_MAX)
    else:
        data.szInfoTitle = 'tgma'
        data.szInfo = limit(summary, INFO_MAX)
    data.dwInfoFlags = NIIF_WARNING if urgent else NIIF_INFO
    return data


def flat_menu(menu):
    """The entries of the menu, then those of its submenus in the order of their parents."""
    return list(menu) + [child for entry in menu for child in entry.get('children') or []]


def menu_items(menu):
    """The popup menu as (flags, id, text, icon) tuples, from the entries of tray.menu_model,
    in the order of flat_menu. The id of an entry is its place in that list, from 1 (0 means
    no choice); a separator has the id 0. An '&' is doubled: alone it would mark a shortcut
    letter."""
    items = []
    for index, entry in enumerate(flat_menu(menu)):
        if entry.get('separator'):
            items.append((MF_SEPARATOR, 0, None, ''))
            continue
        flags = MF_STRING if entry.get('enabled') else MF_STRING | MF_GRAYED
        items.append((flags, index + 1, (entry.get('text') or '').replace('&', '&&'), entry.get('icon') or ''))
    return items


def entry_of(menu, command):
    """The entry of the id that the popup menu returned, or None."""
    entries = flat_menu(menu)
    if 1 <= command <= len(entries) and not entries[command - 1].get('separator'):
        return entries[command - 1]
    return None


def best_pixmap(pixmaps, size):
    """The (width, height, ARGB bytes) to use for an icon of 'size' pixels: the smallest that
    is at least that large, else the largest."""
    if not pixmaps:
        return None
    ordered = sorted(pixmaps, key=lambda pixmap: pixmap[0])
    for pixmap in ordered:
        if pixmap[0] >= size:
            return pixmap
    return ordered[-1]


def bgra_bits(argb, premultiply=False):
    """Pixels given as ARGB bytes in network order (A, R, G, B), as the bytes of a 32-bit
    Windows bitmap (B, G, R, A). An icon keeps its colours as they are; a bitmap drawn in a
    menu needs them multiplied by the alpha."""
    out = bytearray(len(argb))
    for offset in range(0, len(argb), 4):
        a, r, g, b = argb[offset], argb[offset + 1], argb[offset + 2], argb[offset + 3]
        if premultiply:
            r, g, b = r * a // 255, g * a // 255, b * a // 255
        out[offset:offset + 4] = bytes((b, g, r, a))
    return bytes(out)


def bitmap_info(size):
    """The header of a square 32-bit bitmap whose first row is the top one."""
    info = BITMAPINFO()
    info.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    info.bmiHeader.biWidth = size
    info.bmiHeader.biHeight = -size  # negative: rows from the top
    info.bmiHeader.biPlanes = 1
    info.bmiHeader.biBitCount = 32
    info.bmiHeader.biCompression = 0  # BI_RGB
    return info


def mask_bits(size):
    """The bytes of an all-zero 1-bit mask of a square icon: each row ends on a 16-bit
    boundary. The alpha of the colour bitmap says what is transparent."""
    return bytes(((size + 15) // 16) * 2 * size)


def message_box_flags(warning=False, question=True):
    """The flags of the question box (Yes/No, with a question or a warning sign) or of the
    notice box (OK), shown in front of the other windows."""
    if not question:
        return MB_OK | MB_SETFOREGROUND | MB_TOPMOST
    return MB_YESNO | (MB_ICONWARNING if warning else MB_ICONQUESTION) | MB_SETFOREGROUND | MB_TOPMOST


# ---------------------------------------------------------------- Windows calls (only below this line)

def _libraries():
    """user32, shell32, gdi32 and kernel32, with the types of every function used: a handle
    is a pointer, which the default (int) return type would cut on 64-bit Windows."""
    user32 = ctypes.WinDLL('user32', use_last_error=True)
    shell32 = ctypes.WinDLL('shell32', use_last_error=True)
    gdi32 = ctypes.WinDLL('gdi32', use_last_error=True)
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    wide = ctypes.c_wchar_p
    types = {
        user32: {
            'RegisterClassW': (WORD, [ctypes.c_void_p]),
            'CreateWindowExW': (HANDLE, [DWORD, wide, wide, DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                         ctypes.c_int, HANDLE, HANDLE, HANDLE, ctypes.c_void_p]),
            'DefWindowProcW': (LRESULT, [HANDLE, UINT, WPARAM, LPARAM]),
            'DestroyWindow': (ctypes.c_int, [HANDLE]),
            'PostQuitMessage': (None, [ctypes.c_int]),
            'PostMessageW': (ctypes.c_int, [HANDLE, UINT, WPARAM, LPARAM]),
            'GetMessageW': (ctypes.c_int, [ctypes.c_void_p, HANDLE, UINT, UINT]),
            'TranslateMessage': (ctypes.c_int, [ctypes.c_void_p]),
            'DispatchMessageW': (LRESULT, [ctypes.c_void_p]),
            'RegisterWindowMessageW': (UINT, [wide]),
            'SetTimer': (ctypes.c_size_t, [HANDLE, ctypes.c_size_t, UINT, ctypes.c_void_p]),
            'KillTimer': (ctypes.c_int, [HANDLE, ctypes.c_size_t]),
            'CreatePopupMenu': (HANDLE, []),
            'AppendMenuW': (ctypes.c_int, [HANDLE, UINT, ctypes.c_size_t, wide]),
            'SetMenuItemInfoW': (ctypes.c_int, [HANDLE, UINT, ctypes.c_int, ctypes.c_void_p]),
            'TrackPopupMenu': (ctypes.c_int, [HANDLE, UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, HANDLE,
                                              ctypes.c_void_p]),
            'DestroyMenu': (ctypes.c_int, [HANDLE]),
            'GetCursorPos': (ctypes.c_int, [ctypes.c_void_p]),
            'SetForegroundWindow': (ctypes.c_int, [HANDLE]),
            'CreateIconIndirect': (HANDLE, [ctypes.c_void_p]),
            'DestroyIcon': (ctypes.c_int, [HANDLE]),
            'GetSystemMetrics': (ctypes.c_int, [ctypes.c_int]),
            'MessageBoxW': (ctypes.c_int, [HANDLE, wide, wide, UINT]),
        },
        shell32: {'Shell_NotifyIconW': (ctypes.c_int, [DWORD, ctypes.c_void_p])},
        gdi32: {
            'CreateDIBSection': (HANDLE, [HANDLE, ctypes.c_void_p, UINT, ctypes.c_void_p, HANDLE, DWORD]),
            'CreateBitmap': (HANDLE, [ctypes.c_int, ctypes.c_int, UINT, UINT, ctypes.c_void_p]),
            'DeleteObject': (ctypes.c_int, [HANDLE]),
        },
        kernel32: {
            'GetModuleHandleW': (HANDLE, [wide]),
            'CreateMutexW': (HANDLE, [ctypes.c_void_p, ctypes.c_int, wide]),
            'CloseHandle': (ctypes.c_int, [HANDLE]),
        },
    }
    for library, functions in types.items():
        for name, (result, arguments) in functions.items():
            function = getattr(library, name)
            function.restype = result
            function.argtypes = arguments
    return user32, shell32, gdi32, kernel32


def take_mutex(name):
    """The handle of the named mutex when this process created it, or None when another
    process holds it. The mutex lives until this process ends."""
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.CreateMutexW.restype = HANDLE
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    kernel32.CloseHandle.argtypes = [HANDLE]
    ctypes.set_last_error(0)
    handle = kernel32.CreateMutexW(None, 0, name)
    if not handle:
        raise TrayUnavailable('The mutex of the tray could not be created (error {}).'.format(ctypes.get_last_error()))
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return None
    return handle


def check(project_dir):
    """(code, message): 0 when the tray of this project runs, 3 when it does not."""
    if tray_mutex.test_tray_mutex(project_dir):
        return 0, 'The tray is already running.'
    return 3, ''


def open_icon(project_dir, on_wait=None, say=None):
    """The icon of a project, ready to run, or None when this project already has its tray.
    Windows always has a notification area: nothing is waited for."""
    if not ON_WINDOWS:
        raise TrayUnavailable('This backend draws the tray icon on Windows only.')
    mutex = take_mutex(tray_mutex.get_tray_mutex_name(project_dir))
    if mutex is None:
        return None
    return Icon(mutex)


class Icon:
    """The icon in the notification area, its popup menu and its hidden window."""

    def __init__(self, mutex=None):
        self.mutex = mutex
        self.handler = None  # the tray.TrayController, once run() has it
        self.view = dict(EMPTY_VIEW)
        self.window = None
        self.posted = collections.deque()  # functions to run in the window's thread
        self.icons = {}  # (colour, badge) -> icon handle
        self.dots = {}  # colour name -> bitmap handle
        self.shown_icon = None
        self.taskbar_created = 0
        self.callback = None  # kept: Windows calls it for as long as the window lives
        self.user32 = self.shell32 = self.gdi32 = self.kernel32 = None

    # ------------------------------------------------ what tray.py calls

    def update(self, view):
        """Shows a new view: the icon and its hover text. The menu is built when it opens."""
        self.view = view
        if self.window:
            self.show(NIM_MODIFY)

    def post(self, function):
        """Runs a function in the window's thread. Safe from any thread."""
        self.posted.append(function)
        if self.window:
            self.user32.PostMessageW(self.window, WM_POSTED, 0, 0)

    def notify(self, summary, body, urgent):
        if self.window:
            data = balloon_data(self.window, summary, body, urgent)
            self.shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(data))

    def confirm(self, question, warning=False):
        """Asks a yes/no question in a message box and waits for the answer."""
        return self.user32.MessageBoxW(None, question, 'tgma', message_box_flags(warning)) == IDYES

    def notice(self, text):
        """A message about a click that did not work."""
        self.user32.MessageBoxW(None, text, 'tgma', message_box_flags(question=False))

    def quit(self):
        if self.window:
            self.user32.DestroyWindow(self.window)

    def run(self, handler, poll_seconds):
        """Shows the icon and serves it until quit(). 'handler' gets start(), then tick()
        every poll_seconds, activate() for a click on the icon and click(entry) for a click
        on a menu entry."""
        self.handler = handler
        self.user32, self.shell32, self.gdi32, self.kernel32 = _libraries()
        user32 = self.user32
        instance = self.kernel32.GetModuleHandleW(None)
        procedure = ctypes.WINFUNCTYPE(LRESULT, HANDLE, UINT, WPARAM, LPARAM)
        self.callback = procedure(self.on_message)
        window_class = WNDCLASSW()
        window_class.lpfnWndProc = ctypes.cast(self.callback, ctypes.c_void_p).value
        window_class.hInstance = instance
        window_class.lpszClassName = CLASS_NAME
        if not user32.RegisterClassW(ctypes.byref(window_class)):
            raise TrayUnavailable('The window class of the tray could not be registered (error {}).'.format(
                ctypes.get_last_error()))
        # A plain hidden window, not a message-only one: only a top-level window is told that
        # the taskbar was created again (after an Explorer restart).
        self.window = user32.CreateWindowExW(0, CLASS_NAME, 'tgma tray', 0, 0, 0, 0, 0, None, None, instance, None)
        if not self.window:
            raise TrayUnavailable('The window of the tray could not be created (error {}).'.format(
                ctypes.get_last_error()))
        self.taskbar_created = user32.RegisterWindowMessageW('TaskbarCreated')
        try:
            self.show(NIM_ADD)
            user32.SetTimer(self.window, TIMER_ID, int(poll_seconds * 1000), None)
            handler.start()
            user32.PostMessageW(self.window, WM_POSTED, 0, 0)  # what was posted before the window existed
            message = MSG()
            while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(message))
                user32.DispatchMessageW(ctypes.byref(message))
        finally:
            self.close()

    # ------------------------------------------------ window

    def on_message(self, window, message, wparam, lparam):
        """The window procedure. An error here must not reach Windows: it is printed."""
        try:
            if message == WM_TRAY:
                if lparam in (WM_LBUTTONUP, WM_MBUTTONUP):
                    self.handler.activate()
                elif lparam in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    self.show_menu()
                return 0
            if message == WM_TIMER:
                self.handler.tick()
                return 0
            if message == WM_POSTED:
                while self.posted:
                    self.posted.popleft()()
                return 0
            if message == WM_DESTROY:
                self.user32.PostQuitMessage(0)
                return 0
            if self.taskbar_created and message == self.taskbar_created:
                self.shown_icon = None
                self.show(NIM_ADD)  # Explorer restarted: the icon is gone, add it again
                return 0
        except Exception as error:
            print('Tray error: {}: {}'.format(type(error).__name__, error), file=sys.stderr)
            return 0
        return self.user32.DefWindowProcW(window, message, wparam, lparam)

    def show(self, action):
        """Adds the icon to the notification area, or updates it, from the current view."""
        view = self.view
        data = notify_data(self.window, self.icon_handle(view), view.get('hover') or 'tgma')
        self.shell32.Shell_NotifyIconW(action, ctypes.byref(data))

    def icon_handle(self, view):
        """The icon of the view's colour and badge, made once per pair."""
        key = (view.get('color'), view.get('badge'))
        if key not in self.icons:
            pixmap = best_pixmap(view.get('pixmaps') or [], self.user32.GetSystemMetrics(SM_CXSMICON))
            if pixmap is None:
                return None
            size, _height, argb = pixmap
            color = self.bitmap(size, bgra_bits(argb))
            mask = self.gdi32.CreateBitmap(size, size, 1, 1, mask_bits(size))
            info = ICONINFO(1, 0, 0, mask, color)
            self.icons[key] = self.user32.CreateIconIndirect(ctypes.byref(info))
            self.gdi32.DeleteObject(color)
            self.gdi32.DeleteObject(mask)
        return self.icons[key]

    def bitmap(self, size, bits):
        """A 32-bit bitmap holding these pixels."""
        info = bitmap_info(size)
        memory = ctypes.c_void_p()
        handle = self.gdi32.CreateDIBSection(None, ctypes.byref(info), 0, ctypes.byref(memory), None, 0)
        if handle and memory:
            ctypes.memmove(memory, bits, len(bits))
        return handle

    def dot_handle(self, name):
        """The bitmap of the small disc that precedes a menu line, made once per colour."""
        if name not in self.dots:
            dot = (self.view.get('dots') or {}).get(name)
            self.dots[name] = self.bitmap(dot[0], bgra_bits(dot[1], premultiply=True)) if dot else None
        return self.dots[name]

    def set_dot(self, menu, position, icon):
        """Puts the disc of colour 'icon', if any, before the line at 'position' of a menu."""
        handle = self.dot_handle(icon) if icon else None
        if handle:
            info = MENUITEMINFOW()
            info.cbSize = ctypes.sizeof(MENUITEMINFOW)
            info.fMask = MIIM_BITMAP
            info.hbmpItem = handle
            self.user32.SetMenuItemInfoW(menu, position, 1, ctypes.byref(info))

    def show_menu(self):
        """Opens the popup menu at the pointer and runs the entry that was chosen. The menu
        is the view of this moment: a view that comes while it is open changes the next one."""
        user32 = self.user32
        menu = list(self.view.get('menu') or [])
        popup = user32.CreatePopupMenu()
        if not popup:
            return
        try:
            items = menu_items(menu)
            below = iter(items[len(menu):])  # the lines of the submenus
            for position, ((flags, command, text, icon), entry) in enumerate(zip(items, menu)):
                if entry.get('children'):
                    # DestroyMenu of the popup destroys its submenus too.
                    submenu = user32.CreatePopupMenu()
                    for child_position, _child in enumerate(entry['children']):
                        child_flags, child_command, child_text, child_icon = next(below)
                        user32.AppendMenuW(submenu, child_flags, child_command, child_text)
                        self.set_dot(submenu, child_position, child_icon)
                    flags, command = flags | MF_POPUP, submenu
                user32.AppendMenuW(popup, flags, command, text)
                self.set_dot(popup, position, icon)
            point = POINT()
            user32.GetCursorPos(ctypes.byref(point))
            # Without the foreground, the menu would stay open after a click elsewhere.
            user32.SetForegroundWindow(self.window)
            command = user32.TrackPopupMenu(popup, TPM_RIGHTBUTTON | TPM_NONOTIFY | TPM_RETURNCMD,
                                            point.x, point.y, 0, self.window, None)
            user32.PostMessageW(self.window, WM_NULL, 0, 0)
        finally:
            user32.DestroyMenu(popup)
        entry = entry_of(menu, command)
        if entry is not None:
            self.handler.click(entry)

    def close(self):
        """Removes the icon and frees what was made for it."""
        if self.window:
            data = notify_data(self.window)
            self.shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(data))
            self.user32.KillTimer(self.window, TIMER_ID)
        self.window = None
        for handle in self.icons.values():
            if handle:
                self.user32.DestroyIcon(handle)
        for handle in self.dots.values():
            if handle:
                self.gdi32.DeleteObject(handle)
        self.icons, self.dots = {}, {}
        if self.mutex:
            self.kernel32.CloseHandle(self.mutex)
            self.mutex = None
