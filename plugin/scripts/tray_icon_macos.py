"""The macOS icon of tray.py: an item of the menu bar, drawn by AppKit through the Objective-C
runtime, with ctypes. Nothing to install: PyObjC is not needed.

tray.py decides what the icon shows and does; this file only draws a view (tray.tray_view) and
calls the handler (tray.TrayController) from its loop. As in the other apps of the menu bar,
any click on the icon opens its menu, whose Settings... line opens the settings window.

One tray per project: the file .tgma/state/tray.lock is locked while it runs.

Loading this file needs no Mac: AppKit is opened when the icon starts.
"""
import kit

import ctypes
import os
import queue
import signal
import struct
import subprocess
import sys
import time
import zlib

import notify

NO_DESKTOP = 'No desktop session: the menu bar icon needs a logged in user.'
CONFIRM_TIMEOUT_SECONDS = 300
LOCK_TRIES = 5  # a --check of another process holds the lock for an instant
LOCK_WAIT_SECONDS = 0.1
# The longest wait for an event: how late the loop can see a quit, a signal or a tick.
WAIT_SECONDS = 1.0

ICON_POINTS = 16
ICON_PIXELS = (16, 32)  # a normal and a Retina screen
DOT_POINTS = 12

_ACCESSORY = 1  # NSApplicationActivationPolicyAccessory: no Dock icon and no menu bar of its own
_VARIABLE_LENGTH = -1.0  # NSVariableStatusItemLength
_ANY_EVENT = 0xFFFFFFFFFFFFFFFF  # NSEventMaskAny
_DEFAULT_MODE = 'kCFRunLoopDefaultMode'
# NSActivityUserInitiatedAllowingIdleSystemSleep: no App Nap, and the Mac can still sleep.
_STAY_RESPONSIVE = 0x00FFFFFF & ~(1 << 20)


class TrayUnavailable(Exception):
    """This Mac cannot show the icon now. The message says why."""


# ---------------------------------------------------------------- one tray per project

def lock_path(project_dir):
    return kit.project_path(project_dir, 'state', 'tray.lock')


def take_lock(project_dir):
    """The open lock file when no tray of this project runs, else None. The lock lasts as long
    as the file stays open."""
    import fcntl
    path = lock_path(project_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    stream = open(path, 'a')
    try:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        stream.close()
        return None
    return stream


def has_desktop():
    """Whether this process belongs to a desktop session (not to a plain SSH one)."""
    try:
        graphics = ctypes.CDLL('/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics')
        graphics.CGSessionCopyCurrentDictionary.restype = ctypes.c_void_p
        return bool(graphics.CGSessionCopyCurrentDictionary())
    except (OSError, AttributeError) as error:
        raise TrayUnavailable('The macOS desktop could not be reached: {}'.format(error))


def check(project_dir):
    """(code, message): 0 when the tray of this project runs, 3 when it does not, 2 without a
    desktop session."""
    if not has_desktop():
        return 2, NO_DESKTOP
    lock = take_lock(project_dir)
    if lock is None:
        return 0, 'The tray is already running.'
    lock.close()
    return 3, ''


def open_icon(project_dir, on_wait=None, say=print):
    """The icon of a project, ready to run, or None when this project already has its tray.
    Raises TrayUnavailable without a desktop session. launchd starts the tray once the desktop
    is there, so nothing is waited for: 'on_wait' and 'say' are not used."""
    if not has_desktop():
        raise TrayUnavailable(NO_DESKTOP)
    for left in reversed(range(LOCK_TRIES)):
        lock = take_lock(project_dir)
        if lock is not None:
            return Icon(Cocoa(), lock)
        if left:
            time.sleep(LOCK_WAIT_SECONDS)
    return None


# ---------------------------------------------------------------- pictures and texts

def _chunk(kind, data):
    return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xFFFFFFFF)


def png(size, argb):
    """A square picture of ARGB32 pixels in network byte order, as a PNG file."""
    rows = bytearray()
    for y in range(size):
        rows.append(0)  # no filter
        for x in range(size):
            start = 4 * (y * size + x)
            rows += argb[start + 1:start + 4] + argb[start:start + 1]
    return (b'\x89PNG\r\n\x1a\n' + _chunk(b'IHDR', struct.pack('>IIBBBBB', size, size, 8, 6, 0, 0, 0))
            + _chunk(b'IDAT', zlib.compress(bytes(rows))) + _chunk(b'IEND', b''))


def question_command(question, warning=False):
    """The osascript command that asks a yes/no question: exit code 0 for Yes, 1 for Cancel.
    The text is an argument, never part of the script."""
    return ['osascript', '-e', 'on run argv',
            '-e', 'display dialog (item 1 of argv) with title "tgma" buttons {{"Cancel", "Yes"}} '
                  'default button "{}" cancel button "Cancel" with icon {}'.format(
                      'Cancel' if warning else 'Yes', 'caution' if warning else 'note'),
            '-e', 'end run', '--', question]


def menu_structure(menu):
    """What cannot change without a new menu: here all of it, but not the empty menu."""
    return [(entry['text'], entry['enabled'], entry['separator'], entry['icon'], entry['tooltip'], entry['kind'],
             entry['target'], menu_structure(entry.get('children') or [])) for entry in menu]


# ---------------------------------------------------------------- Objective-C

class Size(ctypes.Structure):
    _fields_ = [('width', ctypes.c_double), ('height', ctypes.c_double)]


class Cocoa:
    """The few calls of the Objective-C runtime the icon needs."""

    def __init__(self):
        try:
            self.runtime = ctypes.CDLL('/usr/lib/libobjc.A.dylib')
            ctypes.CDLL('/System/Library/Frameworks/AppKit.framework/AppKit')
        except OSError as error:
            raise TrayUnavailable('AppKit could not be loaded: {}'.format(error))
        pointer, text = ctypes.c_void_p, ctypes.c_char_p
        for name, result, arguments in (
                ('objc_getClass', pointer, [text]),
                ('sel_registerName', pointer, [text]),
                ('objc_allocateClassPair', pointer, [pointer, text, ctypes.c_size_t]),
                ('objc_registerClassPair', None, [pointer]),
                ('class_addMethod', ctypes.c_bool, [pointer, pointer, pointer, text])):
            function = getattr(self.runtime, name)
            function.restype, function.argtypes = result, arguments
        self.address = ctypes.cast(self.runtime.objc_msgSend, pointer).value
        self.selectors = {}
        self.kept = []  # the callbacks AppKit calls: Python must not free them

    def selector(self, name):
        if name not in self.selectors:
            self.selectors[name] = self.runtime.sel_registerName(name.encode('ascii'))
        return self.selectors[name]

    def send(self, receiver, name, *arguments, result=ctypes.c_void_p):
        """[receiver name:arguments]. A receiver given as text is a class. A plain int or None
        is an object; a float, a bool, bytes or a ctypes value goes as what it is."""
        if isinstance(receiver, str):
            receiver = self.runtime.objc_getClass(receiver.encode('ascii'))
        types = []
        for value in arguments:
            if isinstance(value, bool):
                types.append(ctypes.c_bool)
            elif isinstance(value, float):
                types.append(ctypes.c_double)
            elif isinstance(value, bytes):
                types.append(ctypes.c_char_p)
            elif value is None or isinstance(value, int):
                types.append(ctypes.c_void_p)
            else:
                types.append(type(value))
        # The type of each argument is given: objc_msgSend cannot be called as a function with
        # a variable list of arguments on Apple silicon.
        call = ctypes.CFUNCTYPE(result, ctypes.c_void_p, ctypes.c_void_p, *types)(self.address)
        return call(receiver, self.selector(name), *arguments)

    def new(self, name):
        return self.send(self.send(name, 'alloc'), 'init')

    def text(self, value):
        """An NSString, which lives as long as the current pool."""
        return self.send('NSString', 'stringWithUTF8String:',
                         str(value).replace('\0', ' ').encode('utf-8', errors='replace'))

    def read(self, string):
        """The Python text of an NSString."""
        value = self.send(string, 'UTF8String', result=ctypes.c_char_p) if string else None
        return value.decode('utf-8') if value else ''

    def image(self, pictures, points):
        """An NSImage of points x points from [(pixels, ARGB32 bytes)], one per screen
        density. The caller owns it."""
        image = self.send(self.send('NSImage', 'alloc'), 'initWithSize:', Size(points, points))
        for pixels, argb in pictures:
            data = png(pixels, argb)
            picture = self.send('NSBitmapImageRep', 'imageRepWithData:',
                                self.send('NSData', 'dataWithBytes:length:', data, ctypes.c_ulong(len(data))))
            self.send(picture, 'setSize:', Size(points, points), result=None)
            self.send(image, 'addRepresentation:', picture, result=None)
        return image

    def new_target(self, methods):
        """An object whose methods, {selector: function of one argument}, are Python ones."""
        name = 'TGMATrayTarget{}'.format(id(self)).encode('ascii')
        target = self.runtime.objc_allocateClassPair(self.runtime.objc_getClass(b'NSObject'), name, 0)
        kind = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
        for selector, function in methods.items():
            callback = kind(lambda _self, _selector, argument, function=function: function(argument))
            self.kept.append(callback)
            self.runtime.class_addMethod(target, self.selector(selector), ctypes.cast(callback, ctypes.c_void_p), b'v@:@')
        self.runtime.objc_registerClassPair(target)
        return self.send(self.send(target, 'alloc'), 'init')


# ---------------------------------------------------------------- icon

class Icon:
    """The icon and its menu. All of it runs in the main thread, except post and confirm."""

    def __init__(self, cocoa, lock):
        self.cocoa = cocoa
        self.lock = lock
        self.handler = None  # the tray.TrayController, once run() has it
        self.view = None
        self.done = False
        self.posted = queue.Queue()
        self.images = {}
        self.item = self.target = None
        self.shown = None  # the structure of the menu on screen
        self.menu_open = False
        # The entries by menu item number. A number is never used twice, and those of the menu
        # before are kept: AppKit can send a click after the menu was replaced.
        self.entries, self.old_entries, self.last_number = {}, {}, 0

    # ------------------------------------------------ what tray.py calls

    def update(self, view):
        """Shows a new view. The menu changes only once it is closed."""
        old, self.view = self.view or {}, view
        send = self.cocoa.send
        button = send(self.item, 'button')
        if (old.get('color'), old.get('badge')) != (view['color'], view['badge']):
            send(button, 'setImage:', self.icon_image(view), result=None)
        if old.get('tooltip') != view['tooltip']:
            send(button, 'setToolTip:', self.cocoa.text('\n'.join(view['tooltip'])), result=None)
        if old.get('title') != view['title']:
            send(button, 'setAccessibilityLabel:', self.cocoa.text(view['title']), result=None)
        self.sync_menu()

    def post(self, function):
        """Runs a function in the icon's loop. Safe from any thread."""
        self.posted.put(function)
        self.cocoa.send(self.target, 'performSelectorOnMainThread:withObject:waitUntilDone:',
                        ctypes.c_void_p(self.cocoa.selector('runPosted:')), None, False, result=None)

    def notify(self, summary, body, urgent):
        """Does not wait: a first notification can take a second."""
        try:
            subprocess.Popen(notify.mac_command([summary, body]), stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as error:
            print('Could not notify: {}'.format(error), file=sys.stderr)

    def confirm(self, question, warning=False):
        """Asks a yes/no question and waits for the answer: call it from a thread other than
        the loop's."""
        try:
            return kit.run(question_command(question, warning), timeout=CONFIRM_TIMEOUT_SECONDS).code == 0
        except (OSError, subprocess.TimeoutExpired) as error:
            print('Could not ask: {}'.format(error), file=sys.stderr)
            return False

    def notice(self, text):
        """A message about a click that did not work."""
        self.notify('tgma', text, False)

    def quit(self):
        self.done = True

    def run(self, handler, poll_seconds):
        """Shows the icon and serves it until quit() or SIGTERM. 'handler' gets start(), then
        tick() every poll_seconds and click(entry) for a click on a menu entry."""
        cocoa, send = self.cocoa, self.cocoa.send
        self.handler = handler
        signal.signal(signal.SIGTERM, lambda *_signal: self.quit())
        pool = cocoa.new('NSAutoreleasePool')
        app = send('NSApplication', 'sharedApplication')
        send(app, 'setActivationPolicy:', ctypes.c_long(_ACCESSORY), result=ctypes.c_bool)
        activity = send(send('NSProcessInfo', 'processInfo'), 'beginActivityWithOptions:reason:',
                        ctypes.c_uint64(_STAY_RESPONSIVE), cocoa.text('tgma menu bar icon'))
        send(activity, 'retain')
        self.target = cocoa.new_target({'runPosted:': lambda _none: self.run_posted(), 'clicked:': self.clicked,
                                        'menuWillOpen:': lambda _menu: self.menu_changed(True),
                                        'menuDidClose:': lambda _menu: self.menu_changed(False)})
        bar = send('NSStatusBar', 'systemStatusBar')
        self.item = send(send(bar, 'statusItemWithLength:', _VARIABLE_LENGTH), 'retain')
        send(app, 'finishLaunching', result=None)
        handler.start()
        send(pool, 'drain', result=None)
        next_tick = time.monotonic() + poll_seconds
        while not self.done:
            pool = cocoa.new('NSAutoreleasePool')
            until = send('NSDate', 'dateWithTimeIntervalSinceNow:', WAIT_SECONDS)
            event = send(app, 'nextEventMatchingMask:untilDate:inMode:dequeue:', ctypes.c_uint64(_ANY_EVENT), until,
                         cocoa.text(_DEFAULT_MODE), True)
            if event:
                send(app, 'sendEvent:', event, result=None)
            if not self.done and time.monotonic() >= next_tick:
                next_tick = time.monotonic() + poll_seconds
                handler.tick()
            send(pool, 'drain', result=None)
        send(bar, 'removeStatusItem:', self.item, result=None)
        self.lock.close()

    # ------------------------------------------------ pictures and menu

    def icon_image(self, view):
        key = (view['color'], view['badge'])
        if key not in self.images:
            pictures = [(width, data) for width, _height, data in view['pixmaps'] if width in ICON_PIXELS]
            self.images[key] = self.cocoa.image(pictures, ICON_POINTS)
        return self.images[key]

    def dot_image(self, name):
        if name not in self.images and name in self.view['dots']:
            self.images[name] = self.cocoa.image([self.view['dots'][name]], DOT_POINTS)
        return self.images.get(name)

    def sync_menu(self):
        if self.menu_open or self.view is None:
            return
        structure = menu_structure(self.view['menu'])
        if structure == self.shown:
            return
        self.shown = structure
        self.old_entries, self.entries = self.entries, {}
        menu = self.build_menu(self.view['menu'])
        self.cocoa.send(menu, 'setDelegate:', self.target, result=None)
        self.cocoa.send(self.item, 'setMenu:', menu, result=None)
        self.cocoa.send(menu, 'release', result=None)  # the icon keeps it

    def build_menu(self, entries):
        """An NSMenu of the entries. The caller owns it."""
        cocoa, send = self.cocoa, self.cocoa.send
        menu = cocoa.new('NSMenu')
        send(menu, 'setAutoenablesItems:', False, result=None)
        for entry in entries:
            if entry['separator']:
                send(menu, 'addItem:', send('NSMenuItem', 'separatorItem'), result=None)
                continue
            line = send(send('NSMenuItem', 'alloc'), 'initWithTitle:action:keyEquivalent:', cocoa.text(entry['text']),
                        ctypes.c_void_p(cocoa.selector('clicked:')), cocoa.text(''))
            self.last_number += 1
            self.entries[self.last_number] = entry
            send(line, 'setTag:', ctypes.c_long(self.last_number), result=None)
            send(line, 'setTarget:', self.target, result=None)
            send(line, 'setEnabled:', bool(entry['enabled']), result=None)
            if entry['tooltip']:
                send(line, 'setToolTip:', cocoa.text(entry['tooltip']), result=None)
            if entry['icon']:
                send(line, 'setImage:', self.dot_image(entry['icon']), result=None)
            if entry.get('children'):
                children = self.build_menu(entry['children'])
                send(line, 'setSubmenu:', children, result=None)
                send(children, 'release', result=None)
            send(menu, 'addItem:', line, result=None)
            send(line, 'release', result=None)
        return menu

    # ------------------------------------------------ what AppKit calls

    def run_posted(self):
        while True:
            try:
                function = self.posted.get_nowait()
            except queue.Empty:
                return
            function()

    def menu_changed(self, is_open):
        self.menu_open = is_open
        if not is_open:
            self.sync_menu()

    def clicked(self, line):
        number = self.cocoa.send(line, 'tag', result=ctypes.c_long)
        entry = self.entries.get(number) or self.old_entries.get(number)
        if entry is not None and not entry.get('children') and self.handler is not None:
            self.handler.click(entry)
