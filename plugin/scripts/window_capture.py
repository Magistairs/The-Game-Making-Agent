"""Saves the picture of a window as a PNG file, with the standard library only.

The settings window uses it for the screenshots of the documentation (dashboard.py
--capture-dir, tools/capture.py). The windows to picture never show on the user's desktop
(private_display): they are drawn on a virtual display of Xvfb on Linux, and on a hidden
desktop on Windows. The pixels are read from the window itself: with Xlib on Linux
(XGetImage) and with GDI on Windows (PrintWindow), both through ctypes, loaded only when a
picture is taken. The PNG writer needs no display.
"""
import kit  # noqa: F401  (every kit script loads kit first: it checks the Python version)

import atexit
import contextlib
import ctypes
import ctypes.util
import os
import secrets
import select
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
import zlib

ON_WINDOWS = os.name == 'nt'
ON_MAC = sys.platform == 'darwin'


class CaptureError(Exception):
    """The picture could not be taken."""


class DisplayUnavailable(CaptureError):
    """There is no private display: a window would show on the user's desktop."""


# ---------------------------------------------------------------- the private display

XVFB_SCREEN = '1920x1200x24'
XVFB_START_SECONDS = 20
NO_XVFB = 'Capturing needs Xvfb, so that no window shows on your desktop: sudo apt install xvfb (Debian, Ubuntu).'
PR_SET_PDEATHSIG = 1
XAUTH_FAMILY_WILD = 0xffff
XAUTH_COOKIE_NAME = b'MIT-MAGIC-COOKIE-1'
XAUTH_COOKIE_BYTES = 16


def _xauth_field(value):
    return struct.pack('>H', len(value)) + value


def xauth_entry(cookie):
    """One wildcard MIT-MAGIC-COOKIE-1 Xauthority record, so Xvfb can load it before
    -displayfd picks a display number."""
    return (struct.pack('>H', XAUTH_FAMILY_WILD)
            + _xauth_field(b'')
            + _xauth_field(b'')
            + _xauth_field(XAUTH_COOKIE_NAME)
            + _xauth_field(cookie))


def write_xauth_file():
    """Creates a private (0700) temporary directory holding an Xauthority file (0600) with
    a random MIT-MAGIC-COOKIE-1. Returns (auth_dir, auth_path)."""
    auth_dir = tempfile.mkdtemp(prefix='tgma-xvfb-')
    auth_path = os.path.join(auth_dir, 'Xauthority')
    try:
        fd = os.open(auth_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as file:
            file.write(xauth_entry(secrets.token_bytes(XAUTH_COOKIE_BYTES)))
    except BaseException:
        shutil.rmtree(auth_dir, ignore_errors=True)
        raise
    return auth_dir, auth_path


def _restore_env(name, previous):
    if previous is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = previous


def stop_xvfb(process):
    process.terminate()
    try:
        process.wait(5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def start_xvfb():
    """Starts Xvfb on a free display number, which it chooses, with a per-run
    MIT-MAGIC-COOKIE-1. Returns (process, ':<number>', auth_dir, auth_path)."""
    program = shutil.which('Xvfb')
    if not program:
        raise DisplayUnavailable(NO_XVFB)
    auth_dir, auth_path = write_xauth_file()
    # A capture that is killed (timeout) runs no cleanup: Linux then ends Xvfb with it.
    prctl = getattr(ctypes.CDLL(None), 'prctl', None)
    end_with_parent = (lambda: prctl(PR_SET_PDEATHSIG, signal.SIGTERM)) if prctl else None
    process = None
    try:
        read_end, write_end = os.pipe()
        try:
            try:
                process = subprocess.Popen(
                    [program, '-displayfd', str(write_end), '-screen', '0', XVFB_SCREEN, '-nolisten', 'tcp',
                     '-auth', auth_path],
                    pass_fds=(write_end,), preexec_fn=end_with_parent, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            finally:
                os.close(write_end)
            number = b''
            deadline = time.monotonic() + XVFB_START_SECONDS
            while not number.endswith(b'\n'):
                if not select.select([read_end], [], [], max(0, deadline - time.monotonic()))[0]:
                    break
                part = os.read(read_end, 16)
                if not part:
                    break
                number += part
        finally:
            os.close(read_end)
        if not number.endswith(b'\n'):
            raise DisplayUnavailable('Xvfb did not start: no picture is taken.')
    except BaseException:
        if process is not None:
            stop_xvfb(process)
        shutil.rmtree(auth_dir, ignore_errors=True)
        raise
    return process, ':' + number.decode('ascii').strip(), auth_dir, auth_path


def use_hidden_desktop():
    """Moves this thread to a new Windows desktop that is never shown. It must come before
    the first window of the thread. Windows removes the desktop when the process ends."""
    user32 = ctypes.WinDLL('user32', use_last_error=True)
    user32.CreateDesktopW.restype = ctypes.c_void_p
    user32.CreateDesktopW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_uint32,
                                      ctypes.c_uint32, ctypes.c_void_p]
    user32.SetThreadDesktop.argtypes = [ctypes.c_void_p]
    desktop = user32.CreateDesktopW('tgma-capture-{}'.format(os.getpid()), None, None, 0, 0x10000000, None)  # GENERIC_ALL
    if not desktop or not user32.SetThreadDesktop(desktop):
        raise DisplayUnavailable('No hidden desktop could be made (error {}): no picture is taken.'.format(
            ctypes.get_last_error()))


@contextlib.contextmanager
def private_display():
    """While it lasts, the windows that this process opens do not show on the user's desktop.
    DisplayUnavailable when that cannot be done. macOS has no private display: its windows
    show."""
    if ON_WINDOWS:
        use_hidden_desktop()
        yield
    elif ON_MAC:
        yield
    else:
        process, display, auth_dir, auth_path = start_xvfb()
        previous_display = os.environ.get('DISPLAY')
        previous_xauth = os.environ.get('XAUTHORITY')
        os.environ['DISPLAY'] = display
        os.environ['XAUTHORITY'] = auth_path
        try:
            yield
        finally:
            _restore_env('DISPLAY', previous_display)
            _restore_env('XAUTHORITY', previous_xauth)
            try:
                stop_xvfb(process)
            finally:
                shutil.rmtree(auth_dir, ignore_errors=True)


def isolate_menu_drawing(arguments):
    """tools/capture.py draws the tray menu in a child process ('--draw-menu') that calls
    nothing of this module before its window: the private display starts when it imports
    the module, and ends with the process. Without one, the process ends here (exit 2)."""
    if '--draw-menu' not in arguments:
        return
    display = private_display()
    try:
        display.__enter__()
    except DisplayUnavailable as error:
        print(error, file=sys.stderr)
        sys.exit(2)
    atexit.register(display.__exit__, None, None, None)


isolate_menu_drawing(sys.argv[1:])


# ---------------------------------------------------------------- PNG

def _chunk(kind, data):
    return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)


def png_bytes(width, height, rgb):
    """A PNG file (8 bits per channel, no alpha) from 'rgb': width * height * 3 bytes, the
    rows from top to bottom."""
    if width <= 0 or height <= 0 or len(rgb) != width * height * 3:
        raise CaptureError('The picture is {} x {} but holds {} bytes.'.format(width, height, len(rgb)))
    stride = width * 3
    rows = bytearray()
    for row in range(height):
        rows.append(0)  # filter: none
        rows += rgb[row * stride:(row + 1) * stride]
    return (b'\x89PNG\r\n\x1a\n'
            + _chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
            + _chunk(b'IDAT', zlib.compress(bytes(rows), 6))
            + _chunk(b'IEND', b''))


def write_png(path, width, height, rgb):
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    with open(path, 'wb') as file:
        file.write(png_bytes(width, height, rgb))
    return path


def read_png_size(path):
    """(width, height) of a PNG file, or None when the file is not one."""
    try:
        with open(path, 'rb') as file:
            head = file.read(24)
    except OSError:
        return None
    if len(head) < 24 or head[:8] != b'\x89PNG\r\n\x1a\n' or head[12:16] != b'IHDR':
        return None
    return struct.unpack('>II', head[16:24])


def pixels_to_rgb(data, width, height, bytes_per_line, bytes_per_pixel=4, red_first=False):
    """The rows of a window image as RGB bytes. A pixel holds blue, green, red (and a
    fourth byte) in this order, or red, green, blue with 'red_first'; a row takes
    'bytes_per_line' bytes, which may be more than its pixels."""
    if bytes_per_pixel not in (3, 4) or bytes_per_line < width * bytes_per_pixel \
            or len(data) < bytes_per_line * height:
        raise CaptureError('The window image has a format that is not handled.')
    rgb = bytearray(width * height * 3)
    first, last = (0, 2) if red_first else (2, 0)
    for row in range(height):
        line = data[row * bytes_per_line:row * bytes_per_line + width * bytes_per_pixel]
        start = row * width * 3
        end = start + width * 3
        rgb[start:end:3] = line[first::bytes_per_pixel]
        rgb[start + 1:end:3] = line[1::bytes_per_pixel]
        rgb[start + 2:end:3] = line[last::bytes_per_pixel]
    return bytes(rgb)


# ---------------------------------------------------------------- Linux (Xlib)

class XImage(ctypes.Structure):
    _fields_ = [('width', ctypes.c_int), ('height', ctypes.c_int), ('xoffset', ctypes.c_int),
                ('format', ctypes.c_int), ('data', ctypes.POINTER(ctypes.c_ubyte)), ('byte_order', ctypes.c_int),
                ('bitmap_unit', ctypes.c_int), ('bitmap_bit_order', ctypes.c_int), ('bitmap_pad', ctypes.c_int),
                ('depth', ctypes.c_int), ('bytes_per_line', ctypes.c_int), ('bits_per_pixel', ctypes.c_int),
                ('red_mask', ctypes.c_ulong), ('green_mask', ctypes.c_ulong), ('blue_mask', ctypes.c_ulong)]


_X_ERROR_HANDLER = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
Z_PIXMAP = 2
ALL_PLANES = 0xffffffff


def grab_x11(window_id, width, height):
    """(width, height, RGB bytes) of an X11 window, which must be shown."""
    name = ctypes.util.find_library('X11')
    if not name:
        raise CaptureError('libX11 is not installed.')
    x11 = ctypes.CDLL(name)
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
    x11.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
    x11.XSetErrorHandler.restype = ctypes.c_void_p
    x11.XSetErrorHandler.argtypes = [ctypes.c_void_p]
    x11.XGetImage.restype = ctypes.POINTER(XImage)
    x11.XGetImage.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int, ctypes.c_uint,
                              ctypes.c_uint, ctypes.c_ulong, ctypes.c_int]
    x11.XFree.argtypes = [ctypes.c_void_p]
    display = x11.XOpenDisplay(None)
    if not display:
        raise CaptureError('No display: the picture cannot be taken.')
    failed = []
    # Xlib ends the program on an error (a window that is not shown, for one): keep it alive.
    handler = _X_ERROR_HANDLER(lambda _display, _event: failed.append(True) or 0)
    previous = x11.XSetErrorHandler(ctypes.cast(handler, ctypes.c_void_p))
    try:
        image = x11.XGetImage(display, window_id, 0, 0, width, height, ALL_PLANES, Z_PIXMAP)
        x11.XSync(display, 0)
        if failed or not image:
            raise CaptureError('The window could not be read: it must be shown on the screen.')
        info = image.contents
        try:
            if info.bits_per_pixel not in (24, 32) or info.byte_order != 0 \
                    or (info.red_mask, info.blue_mask) not in ((0xff0000, 0xff), (0xff, 0xff0000)):
                raise CaptureError('The window image has a format that is not handled.')
            data = ctypes.string_at(info.data, info.bytes_per_line * info.height)
            rgb = pixels_to_rgb(data, info.width, info.height, info.bytes_per_line, info.bits_per_pixel // 8,
                                red_first=info.red_mask == 0xff)
            return info.width, info.height, rgb
        finally:
            # XDestroyImage is a macro: free the pixels, then the structure.
            x11.XFree(ctypes.cast(info.data, ctypes.c_void_p))
            x11.XFree(ctypes.cast(image, ctypes.c_void_p))
    finally:
        x11.XSetErrorHandler(previous)
        x11.XCloseDisplay(display)


# ---------------------------------------------------------------- Windows (GDI)

class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [('biSize', ctypes.c_uint32), ('biWidth', ctypes.c_int32), ('biHeight', ctypes.c_int32),
                ('biPlanes', ctypes.c_uint16), ('biBitCount', ctypes.c_uint16), ('biCompression', ctypes.c_uint32),
                ('biSizeImage', ctypes.c_uint32), ('biXPelsPerMeter', ctypes.c_int32),
                ('biYPelsPerMeter', ctypes.c_int32), ('biClrUsed', ctypes.c_uint32),
                ('biClrImportant', ctypes.c_uint32)]


def bitmap_header(width, height):
    """A 32-bit bitmap whose rows go from top to bottom (a negative height)."""
    header = BITMAPINFOHEADER()
    header.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    header.biWidth, header.biHeight = width, -height
    header.biPlanes, header.biBitCount, header.biCompression = 1, 32, 0
    return header


def grab_windows(window_id, width, height):
    """(width, height, RGB bytes) of a window on Windows, which paints itself into a bitmap
    (PrintWindow): it works on a desktop that is not shown."""
    user32 = ctypes.WinDLL('user32', use_last_error=True)
    gdi32 = ctypes.WinDLL('gdi32', use_last_error=True)
    handle = ctypes.c_void_p
    user32.GetDC.restype = handle
    user32.GetDC.argtypes = [handle]
    user32.ReleaseDC.argtypes = [handle, handle]
    gdi32.CreateCompatibleDC.restype = handle
    gdi32.CreateCompatibleDC.argtypes = [handle]
    gdi32.CreateCompatibleBitmap.restype = handle
    gdi32.CreateCompatibleBitmap.argtypes = [handle, ctypes.c_int, ctypes.c_int]
    gdi32.SelectObject.restype = handle
    gdi32.SelectObject.argtypes = [handle, handle]
    user32.PrintWindow.argtypes = [handle, handle, ctypes.c_uint]
    gdi32.GetDIBits.argtypes = [handle, handle, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p,
                                ctypes.c_uint]
    gdi32.DeleteObject.argtypes = [handle]
    gdi32.DeleteDC.argtypes = [handle]
    window_dc = user32.GetDC(window_id)
    if not window_dc:
        raise CaptureError('The window could not be read.')
    memory_dc = gdi32.CreateCompatibleDC(window_dc)
    bitmap = gdi32.CreateCompatibleBitmap(window_dc, width, height)
    try:
        previous = gdi32.SelectObject(memory_dc, bitmap)
        copied = user32.PrintWindow(window_id, memory_dc, 2)  # PW_RENDERFULLCONTENT
        gdi32.SelectObject(memory_dc, previous)
        data = ctypes.create_string_buffer(width * height * 4)
        header = bitmap_header(width, height)
        rows = gdi32.GetDIBits(memory_dc, bitmap, 0, height, data, ctypes.byref(header), 0)
        if not copied or rows != height:
            raise CaptureError('The window could not be read.')
        return width, height, pixels_to_rgb(data.raw, width, height, width * 4)
    finally:
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(memory_dc)
        user32.ReleaseDC(window_id, window_dc)


# ---------------------------------------------------------------- one entry

def grab_window(window_id, width, height):
    if os.name == 'nt':
        return grab_windows(window_id, width, height)
    return grab_x11(window_id, width, height)


def save_window(path, window_id, width, height):
    """Saves the picture of a shown window (shown on its display, see private_display).
    Returns the path. CaptureError when the window cannot be read."""
    width, height, rgb = grab_window(window_id, width, height)
    return write_png(path, width, height, rgb)
