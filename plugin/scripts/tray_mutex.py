"""The mutex that the tray of a project holds while it runs. The Windows icon
(tray_icon_windows.py) holds it, and start_tray.py looks for it. One tray per project and
per Windows session.
"""
import kit

import hashlib
import os


def _windows():
    return os.name == 'nt'


def _full_path(path):
    """The absolute path as .NET's GetFullPath gives it: a trailing separator is kept."""
    full = os.path.abspath(path)
    if not _windows() and full.startswith('//'):
        full = '/' + full.lstrip('/')
    separators = '\\/' if _windows() else '/'
    if path[-1:] and path[-1] in separators and full[-1:] not in separators:
        full += os.sep
    return full


def _lower_invariant(text):
    """.NET's ToLowerInvariant: one character at a time, so no character changes length
    and a final sigma stays a plain one."""
    return ''.join(char.lower() if len(char.lower()) == 1 else char for char in text)


def _open_mutex(name):
    """True if Windows knows a mutex of this name. Opens it and closes it at once."""
    import ctypes
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.OpenMutexW.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
    kernel32.OpenMutexW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    # SYNCHRONIZE and MUTEX_MODIFY_STATE, the rights that .NET's TryOpenExisting asks for.
    handle = kernel32.OpenMutexW(0x00100001, 0, name)
    if not handle:
        return False
    kernel32.CloseHandle(handle)
    return True


def test_tray_mutex(project_dir):
    """True if the mutex exists, so a tray holds it. Only looks: neither creates nor takes
    it."""
    if not _windows():
        # Named mutexes are a Windows facility, and so is the tray that holds this one.
        return False
    try:
        # A tray started before the kit's rename holds the mutex under the old name.
        return any(_open_mutex(name) for name in get_tray_mutex_names(project_dir))
    except Exception:
        return False


def get_tray_mutex_names(project_dir):
    """The mutex under the kit's name, then under its old one."""
    path = _lower_invariant(_full_path(project_dir).rstrip('\\'))
    digest = hashlib.sha256(path.encode('utf-8')).hexdigest().upper()
    return ['Local\\{}-tray-{}'.format(name, digest) for name in kit.names()]


def get_tray_mutex_name(project_dir):
    return get_tray_mutex_names(project_dir)[0]
