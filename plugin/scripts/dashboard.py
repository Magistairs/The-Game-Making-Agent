"""The settings window of one project, the same on every system (Tk).

    python3 dashboard.py --project-dir DIR                     the window
    python3 dashboard.py --project-dir DIR --quit              closes the window of DIR
    python3 dashboard.py --project-dir DIR --smoke             builds the window, shows nothing
    python3 dashboard.py --project-dir DIR --capture-dir OUT   one PNG of the window in OUT

One window per project: a second start shows the first one. Closing the window hides it;
'Quit' of the tray icon ends it. Its place and size are kept per project in dashboard.json
of the user's tgma folder.

The window is the settings editor, with a bar on top (Pause or Resume the runner, Disable
the project). What it shows is built by dashboard_model.py as plain data; this file only
draws it. Everything slow (a call to settings_edit.py, a button that acts on the runner)
runs in a worker thread and reaches the widgets through a queue that the Tk event loop
empties, so the window never freezes and no widget is touched outside the Tk thread.

Needs Python's Tk: python3-tk on Debian and Ubuntu; part of the python.org installer on
Windows. --capture-dir shows no window on the desktop; on Linux it needs Xvfb. Exit codes of
--smoke and --capture-dir: 0 done, 1 the data or a picture failed, 2 the window cannot be
built (no display, no Tk, or no Xvfb).
"""
import kit

import argparse
import importlib
import json
import os
import queue
import re
import socket
import subprocess
import sys
import threading
import time
import traceback

import dashboard_data
import dashboard_model
import notify
import pause_flag
import tray
import usage_log
import window_capture

ON_WINDOWS = os.name == 'nt'

POLL_MILLISECONDS = 100  # how often the Tk loop takes the results of the worker threads
TIP_MILLISECONDS = 600
SETTINGS_TIMEOUT = 60

MAC_TK_VERSION = 8.6  # the 8.5 of Apple's Python draws an empty window
# Where Homebrew (Apple and Intel processors) and python.org put their Python.
MAC_PYTHONS = ('/opt/homebrew/bin/python3', '/usr/local/bin/python3',
               '/Library/Frameworks/Python.framework/Versions/Current/bin/python3')


class WindowUnavailable(Exception):
    """The window cannot be built on this machine: no display, or Python without Tk."""


# ---------------------------------------------------------------- work without a window

def run_json(command, timeout):
    """Runs a kit command that prints one JSON document and returns it. A failure is an
    answer too: {ok: false, message, errors}."""
    try:
        done = kit.run(command, timeout=timeout)
        if not done.out.strip() and done.err.strip():
            return dashboard_model.failed_doc(done.err.strip())
        return json.loads(done.out)
    except Exception as error:
        return dashboard_model.failed_doc(error)


def log_usage(project_dir, action):
    usage_log.usage_log(project_dir, 'dashboard', action)
    return {'ok': True}


def is_paused(project_dir):
    """Whether the pause flag of the project is set."""
    return bool(pause_flag.get_pause_flag(tray.pause_file(project_dir)))


def is_draining(project_dir):
    """Whether the drain flag of the project is set."""
    return pause_flag.get_drain_flag(tray.drain_file(project_dir))


def has_local_change(project_dir):
    """Whether .tgma/config.json differs from what git holds. False without git or a repository."""
    done = kit.run(['git', '-C', project_dir, 'diff', '--quiet', '--', '.tgma/config.json'], timeout=SETTINGS_TIMEOUT)
    return done.code == 1


def disable_project(project_dir):
    """Runs disable_project.py, as the tray's line does, and waits for it. Returns {ok, message}."""
    done = kit.run(tray.project_script_command('disable-project', project_dir), timeout=tray.DISABLE_TIMEOUT_SECONDS)
    if done.code == 0:
        try:
            with open(tray.quit_marker(project_dir), 'w') as file:  # the tray quits on it
                file.write('{}\n')
        except OSError:
            pass
        return {'ok': True, 'message': dashboard_model.DISABLED_MESSAGE}
    return {'ok': False, 'message': 'Could not disable the project: {}'.format(
        done.err.strip() or 'exit code {}'.format(done.code))}


def system_theme():
    """'dark' when the system asks applications for a dark theme, else 'light'."""
    if ON_WINDOWS:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize') as key:
                return 'light' if winreg.QueryValueEx(key, 'AppsUseLightTheme')[0] else 'dark'
        except OSError:
            return 'light'
    if kit.on_mac():
        # The value exists only while the theme is dark.
        return 'dark' if kit.run(['defaults', 'read', '-g', 'AppleInterfaceStyle']).code == 0 else 'light'
    if ':dark' in os.environ.get('GTK_THEME', '').lower():
        return 'dark'
    try:
        done = kit.run(['gsettings', 'get', 'org.gnome.desktop.interface', 'color-scheme'], timeout=3)
    except Exception:
        return 'light'
    return 'dark' if 'dark' in done.out.lower() else 'light'


def label_width(rows):
    """The width, in characters, of the name column of a group of settings: its longest
    name, so that no name is cut and the editors are aligned."""
    return min(48, max([24] + [len(row['label']) + 2 for row in rows]))


# ---------------------------------------------------------------- one window per project

def instance_paths(project_dir):
    """(lock file, port file) of the window of a project, in the user's tgma folder."""
    name = 'dashboard-{}'.format(tray.get_dashboard_key(project_dir))
    folder = dashboard_model.config_dir()
    return os.path.join(folder, name + '.lock'), os.path.join(folder, name + '.port')


def take_lock(path):
    """The open lock file when no dashboard of this project runs, else None. The lock
    lasts as long as the file stays open."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    file = open(path, 'a+')
    try:
        if ON_WINDOWS:
            import msvcrt
            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        file.close()
        return None
    return file


class Listener:
    """Receives 'show' and 'quit' from a later start of the dashboard of the same project:
    a socket on this machine only, whose port is written in the port file."""

    def __init__(self, port_path, on_word):
        self.port_path = port_path
        self.on_word = on_word
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.socket.bind(('127.0.0.1', 0))
        self.socket.listen(4)
        kit.write_text_atomic(port_path, str(self.socket.getsockname()[1]))
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                connection, _address = self.socket.accept()
            except OSError:
                return  # closed
            try:
                connection.settimeout(2)
                word = connection.recv(16).decode('ascii', 'replace').strip()
            except OSError:
                word = ''
            finally:
                connection.close()
            if word in ('show', 'quit'):
                self.on_word(word)

    def close(self):
        try:
            self.socket.close()
        except OSError:
            pass
        try:
            os.remove(self.port_path)
        except OSError:
            pass


def send_word(port_path, word, seconds=3.0):
    """Sends 'show' or 'quit' to the running dashboard. False when none answered."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            port = int((kit.read_text(port_path, default='') or '').strip())
            with socket.create_connection(('127.0.0.1', port), timeout=1) as connection:
                connection.sendall((word + '\n').encode('ascii'))
            return True
        except (OSError, ValueError):
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.1)


def quit_running(project_dir, seconds=5.0):
    """Closes the window of a project when one runs, and waits for its end. Returns at once
    when none runs."""
    lock_path, port_path = instance_paths(project_dir)
    lock = take_lock(lock_path)
    if lock is not None:
        lock.close()
        return False
    if not send_word(port_path, 'quit', seconds=2.0):
        return False
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        lock = take_lock(lock_path)
        if lock is not None:
            lock.close()
            break
        time.sleep(0.1)
    return True


# ---------------------------------------------------------------- Tk

class TkUnusable(WindowUnavailable):
    """This Python has no Tk that can draw the window. Another Python may have one."""


def load_tk():
    """The tkinter module with ttk, font and messagebox loaded. Tk is loaded here and not
    when this file is imported: the model and the commands need no display."""
    try:
        tkinter = importlib.import_module('tkinter')
        for name in ('ttk', 'font', 'messagebox'):
            importlib.import_module('tkinter.' + name)
    except ImportError as error:
        raise TkUnusable("Python's Tk is not installed ({}): install the python3-tk package (Debian, Ubuntu) "
                         'or python-tk (Homebrew); on Windows it is part of the python.org installer.'.format(error))
    if kit.on_mac() and tkinter.TkVersion < MAC_TK_VERSION:
        raise TkUnusable("The Tk {} of this Python ({}) draws an empty window: install Homebrew's python-tk, or Python "
                         'from python.org.'.format(tkinter.TkVersion, sys.executable))
    return tkinter


def find_mac_python():
    """A Python of this Mac whose Tk can draw the window, or ''. The tray keeps the Python it was
    set up with, often Apple's, whose Tk is too old."""
    probe = 'import sys, tkinter; sys.exit(sys.version_info < (3, 9) or tkinter.TkVersion < {})'.format(MAC_TK_VERSION)
    for path in MAC_PYTHONS:
        try:
            # -I: else a tkinter.py of the project folder would run.
            if os.path.exists(path) and kit.run([path, '-I', '-c', probe], timeout=20).code == 0:
                return path
        except subprocess.TimeoutExpired:
            pass
    return ''


def without_tk(error, arguments):
    """The window cannot be drawn by this Python. On a Mac, another one takes its place in this
    process; else a notification says what to install, because the tray shows no output."""
    if not kit.on_mac():
        return
    python = find_mac_python()
    if python:
        os.execv(python, [python, os.path.abspath(__file__)] + arguments)
    try:
        notify.notify('tgma: no settings window', str(error))
    except kit.KitError:
        pass  # the message is printed too


def open_root(tkinter):
    try:
        return tkinter.Tk(className='tgma-dashboard')
    except tkinter.TclError:
        raise WindowUnavailable('No display: the window cannot be built.')


class Tips:
    """The tooltips: a small window that appears when the pointer rests on a widget."""

    def __init__(self, tkinter, root, palette):
        self.tkinter, self.root, self.palette = tkinter, root, palette
        self.job = None
        self.window = None

    def add(self, widget, text):
        """'text' is the tooltip, or a function that returns it when it is needed."""
        widget.bind('<Enter>', lambda _event: self.schedule(text), add='+')
        widget.bind('<Leave>', lambda _event: self.hide(), add='+')
        widget.bind('<ButtonPress>', lambda _event: self.hide(), add='+')
        return widget

    def schedule(self, text):
        self.hide()
        self.job = self.root.after(TIP_MILLISECONDS, lambda: self.show(text))

    def show(self, text):
        self.job = None
        if callable(text):
            text = text()
        if not text:
            return
        tkinter = self.tkinter
        window = self.window = tkinter.Toplevel(self.root)
        window.wm_overrideredirect(True)
        label = tkinter.Label(window, text=text, justify='left', wraplength=460, padx=6, pady=3, borderwidth=1,
                              relief='solid', background=self.palette['tipBack'], foreground=self.palette['tipFore'])
        label.pack()
        window.update_idletasks()
        x = min(self.root.winfo_pointerx() + 14, self.root.winfo_screenwidth() - window.winfo_reqwidth() - 4)
        y = self.root.winfo_pointery() + 18
        if y + window.winfo_reqheight() > self.root.winfo_screenheight():
            y = self.root.winfo_pointery() - window.winfo_reqheight() - 8
        window.wm_geometry('+{}+{}'.format(max(0, x), max(0, y)))

    def hide(self):
        if self.job is not None:
            self.root.after_cancel(self.job)
            self.job = None
        if self.window is not None:
            self.window.destroy()
            self.window = None


class Scrolled:
    """A frame that scrolls: 'body' takes the widgets."""

    def __init__(self, ui, parent):
        ttk = ui.ttk
        self.ui = ui
        self.frame = ttk.Frame(parent)
        self.canvas = ui.tkinter.Canvas(self.frame, background=ui.palette['back'], highlightthickness=0, borderwidth=0,
                                        height=60)
        self.bar = ttk.Scrollbar(self.frame, orient='vertical', command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.bar.set)
        self.bar.pack(side='right', fill='y')
        self.canvas.pack(side='left', fill='both', expand=True)
        self.body = ttk.Frame(self.canvas)
        self.item = self.canvas.create_window(0, 0, window=self.body, anchor='nw')
        self.body.bind('<Configure>', lambda _event: self.canvas.configure(scrollregion=self.canvas.bbox('all')))
        self.canvas.bind('<Configure>', lambda event: self.canvas.itemconfigure(self.item, width=event.width))
        ui.wheel_targets.add(self.canvas)

    def clear(self):
        for child in self.body.winfo_children():
            child.destroy()
        self.body.tgma_rows = 0


class Dashboard:
    """The window. 'threads' off runs every job at once in the Tk thread (--smoke,
    --capture-dir and the tests); 'interactive' off asks no question and logs no usage."""

    def __init__(self, tkinter, root, project_dir, theme='light', threads=True, interactive=True, size=None):
        self.tkinter, self.ttk, self.root = tkinter, tkinter.ttk, root
        self.project_dir = project_dir
        self.threads, self.interactive = threads, interactive
        self.palette = dashboard_model.PALETTES.get(theme, dashboard_model.PALETTES['light'])
        self.jobs = queue.Queue()
        self.pending_paused = False
        self.pause_action = 'pause'
        self.drain_action = 'drain'
        self.settings_entries = []
        self.settings_reset = set()
        self.settings_widgets = []
        self.reset_buttons = []
        self.settings_busy = 0
        self.settings_ready = False
        self.local_change = False
        self.loaded_plan = ''
        self.apply_plan_button = None
        self.settings_folded = {}
        self.plan_combo = None
        self.wheel_targets = set()
        self.closed = False
        geometry = dashboard_model.window_geometry(dashboard_model.read_window_settings(), project_dir)
        self.apply_theme()
        self.tips = Tips(tkinter, root, self.palette)
        root.title(dashboard_model.window_title(project_dir))
        root.minsize(*dashboard_model.MIN_SIZE)
        if size:
            root.geometry('{}x{}+40+40'.format(*size))
        elif 'x' in geometry:
            root.geometry('{}x{}+{}+{}'.format(geometry['width'], geometry['height'], geometry['x'], geometry['y']))
        else:
            root.geometry('{}x{}'.format(geometry['width'], geometry['height']))
        root.protocol('WM_DELETE_WINDOW', self.on_close)
        root.report_callback_exception = self.on_error
        self.build()

    # ------------------------------------------ look

    def apply_theme(self):
        tkinter, root, palette = self.tkinter, self.root, self.palette
        back, panel, fore, muted = palette['back'], palette['panel'], palette['fore'], palette['muted']
        self.font = tkinter.font.nametofont('TkDefaultFont')
        self.bold = self.font.copy()
        self.bold.configure(weight='bold')
        root.configure(background=back)
        style = self.style = tkinter.ttk.Style(root)
        style.theme_use('clam')
        style.configure('.', background=back, foreground=fore, fieldbackground=panel, bordercolor=palette['border'],
                        lightcolor=back, darkcolor=back, troughcolor=back, insertcolor=fore,
                        selectbackground=palette['select'], selectforeground=fore, focuscolor=palette['border'])
        style.configure('TButton', background=palette['button'], padding=(8, 3))
        style.map('TButton', background=[('disabled', back), ('active', palette['select'])],
                  foreground=[('disabled', muted)])
        style.configure('Muted.TLabel', foreground=muted)
        style.configure('Bold.TLabel', font=self.bold)
        style.configure('TLabelframe', background=back)
        style.configure('TLabelframe.Label', background=back, foreground=fore, font=self.bold)
        style.configure('TCheckbutton', background=back, indicatorbackground=panel, indicatorforeground=fore)
        style.map('TCheckbutton', background=[('active', back)], foreground=[('disabled', muted)],
                  indicatorbackground=[('disabled', back)])
        for name in ('TCombobox', 'TSpinbox', 'TEntry'):
            style.configure(name, fieldbackground=panel, foreground=fore, arrowcolor=fore, background=palette['button'])
            style.map(name, fieldbackground=[('readonly', panel), ('disabled', back)],
                      foreground=[('disabled', muted)], selectbackground=[('readonly', panel)],
                      selectforeground=[('readonly', fore)])
        style.configure('Vertical.TScrollbar', background=palette['button'], troughcolor=back, arrowcolor=fore)
        style.map('Vertical.TScrollbar', background=[('disabled', back), ('active', palette['select'])],
                  arrowcolor=[('disabled', palette['border'])])
        root.option_add('*TCombobox*Listbox.background', panel)
        root.option_add('*TCombobox*Listbox.foreground', fore)
        root.option_add('*TCombobox*Listbox.selectBackground', palette['select'])
        root.option_add('*TCombobox*Listbox.selectForeground', fore)

    # ------------------------------------------ small builders

    def stack(self, parent, widget, expand=False, pady=(0, 4), padx=0):
        """Puts a widget under the previous ones of 'parent' (a grid of one column, so that
        a widget can be hidden and shown again at its place)."""
        row = getattr(parent, 'tgma_rows', 0)
        parent.tgma_rows = row + 1
        widget.grid(row=row, column=0, sticky='nsew' if expand else 'ew', pady=pady, padx=padx)
        parent.columnconfigure(0, weight=1)
        if expand:
            parent.rowconfigure(row, weight=1)
        return widget

    def show(self, widget, visible):
        if visible:
            widget.grid()
        else:
            widget.grid_remove()

    def button(self, parent, text, command, tip, side='left'):
        button = self.ttk.Button(parent, text=text, command=command)
        button.pack(side=side, padx=(0, 4) if side == 'left' else (4, 0))
        return self.tips.add(button, tip)

    def label(self, parent, text='', tip='', style='TLabel', **options):
        label = self.ttk.Label(parent, text=text, style=style, justify='left', anchor='w', **options)
        if tip:
            self.tips.add(label, tip)
        return label

    def ask(self, title, text):
        if not self.interactive:
            return False
        return bool(self.tkinter.messagebox.askyesno(title, title + '\n\n' + text if text else title, parent=self.root))

    def show_status(self, message):
        self.status.configure(text=message or '')

    # ------------------------------------------ build

    def build(self):
        ttk = self.ttk
        outer = ttk.Frame(self.root, padding=6)
        outer.pack(fill='both', expand=True)
        bar = self.stack(outer, ttk.Frame(outer))
        self.pause_button = self.button(bar, 'Pause after current work', self.on_pause,
                                        'Pause or resume the runner of this project (the pause flag).')
        self.drain_button = self.button(bar, 'Finish PRs, then pause', self.on_drain,
                                        'Drain the runner: it finishes its open PRs, starts nothing new, then pauses '
                                        '(the drain flag).')
        self.disable_button = self.button(bar, 'Disable project...', self.on_disable,
                                          'Remove the scheduled tasks and the logon entry of this project. Asks first.')
        self.drain_badge = self.tips.add(self.ttk.Label(bar, text='', style='Bold.TLabel'),
                                         'The runner is draining: it starts nothing new, then pauses.')
        self.drain_badge.pack(side='left', padx=(8, 0))
        self.status = self.stack(outer, self.label(outer, '', 'The result of the last button of the bar.'))
        self.build_settings(outer)

    def build_settings(self, tab):
        self.settings_note = self.stack(tab, self.label(tab, '', style='Muted.TLabel', wraplength=560))
        bar = self.stack(tab, self.ttk.Frame(tab))
        save = self.save_button = self.button(bar, 'Save', None, 'Validates the changes against the settings schema, runs the config lint, '
                                              'and writes .tgma/config.json here (local, not committed).')
        save.configure(command=lambda: self.on_settings_save(save))
        ticket = self.ticket_button = self.button(bar, 'Commit through a ticket', None, self.settings_ticket_tip)
        ticket.configure(command=lambda: self.on_settings_ticket(ticket))
        self.reload_button = self.button(bar, 'Reload', self.on_settings_reload,
                                         'Reads .tgma/config.json again; asks before dropping edits.')
        self.edits_notice = self.label(bar, '', style='Muted.TLabel')
        self.edits_notice.pack(side='left')
        self.settings_status = self.stack(tab, self.label(tab, '', wraplength=560))
        self.settings_area = Scrolled(self, tab)
        self.stack(tab, self.settings_area.frame, expand=True, pady=0)
        tab.bind('<Configure>', lambda event: [label.configure(wraplength=max(200, event.width - 20))
                                               for label in (self.settings_note, self.settings_status, self.status)])
        for sequence in ('<MouseWheel>', '<Button-4>', '<Button-5>'):
            self.root.bind_all(sequence, self.on_wheel, add='+')
        self.refresh_settings_controls()

    # ------------------------------------------ jobs

    def run_job(self, work, done=None, button=None, status=''):
        """Runs work() outside the Tk thread, then done(its result) in the Tk thread. The
        button stays disabled until then. A failure of work() gives {ok: false, message}."""
        if button is not None:
            button.state(['disabled'])
        if status:
            self.show_status(status)

        def target():
            try:
                result = work()
            except Exception as error:
                result = dashboard_model.failed_doc(error)
            self.jobs.put((done, result, button))

        if self.threads:
            threading.Thread(target=target, daemon=True).start()
        else:
            target()
            self.pump()

    def pump(self):
        """Takes the results that wait. Only the Tk thread calls it."""
        while not self.closed:
            try:
                done, result, button = self.jobs.get_nowait()
            except queue.Empty:
                return
            if button is not None and button.winfo_exists():
                button.state(['!disabled'])
            if done is not None:
                done(result)

    def poll(self):
        try:
            self.pump()
        finally:  # an error goes to on_error, and the next results still come
            if not self.closed:
                self.root.after(POLL_MILLISECONDS, self.poll)

    def usage(self, action):
        if self.interactive:
            self.run_job(lambda: log_usage(self.project_dir, action))

    def on_error(self, kind, error, trace):
        """An error in a callback never ends the window: it is shown and written."""
        self.show_status('Error: {}'.format(error))
        if sys.stderr is not None:
            traceback.print_exception(kind, error, trace)

    # ------------------------------------------ the bar

    def visible(self):
        return self.root.state() != 'withdrawn'

    def tick(self):
        if self.closed:
            return
        if self.visible():
            self.refresh_pause()
            self.refresh_local_change()
        self.root.after(dashboard_model.REFRESH_SECONDS * 1000, self.tick)

    def refresh_pause(self):
        """Reads the pause and drain flags again: the tray or a session may have changed them."""
        if self.pending_paused:
            return
        self.pending_paused = True

        def done(flags):
            self.pending_paused = False
            if isinstance(flags, tuple):
                paused, draining = flags
                self.pause_action, label = dashboard_model.pause_button(paused)
                self.pause_button.configure(text=label)
                self.drain_action, label = dashboard_model.drain_button(draining)
                self.drain_button.configure(text=label)
                self.drain_badge.configure(text='Draining' if draining else '')

        self.run_job(lambda: (is_paused(self.project_dir), is_draining(self.project_dir)), done)

    def refresh_local_change(self):
        """Reads again whether the config file has a change to commit."""
        def done(changed):
            self.local_change = changed is True  # a failed read answers with a document
            self.refresh_settings_controls()

        self.run_job(lambda: has_local_change(self.project_dir), done)

    def start(self):
        """The first reads, then the pause flag every REFRESH_SECONDS."""
        self.refresh_pause()
        self.load_settings()
        self.root.after(POLL_MILLISECONDS, self.poll)
        self.root.after(dashboard_model.REFRESH_SECONDS * 1000, self.tick)

    def on_pause(self):
        action = self.pause_action
        self.usage('button:' + action)

        def done(answer):
            self.show_status(answer.get('message') or '')
            self.refresh_pause()

        self.run_job(lambda: tray.invoke_data_action(action, project_dir=self.project_dir), done, self.pause_button,
                     'Working...')

    def on_drain(self):
        action = self.drain_action
        self.usage('button:' + action)

        def done(answer):
            self.show_status(answer.get('message') or '')
            self.refresh_pause()

        self.run_job(lambda: tray.invoke_data_action(action, project_dir=self.project_dir), done, self.drain_button,
                     'Working...')

    def on_disable(self):
        if not self.ask(*dashboard_model.disable_question(
                tray.get_menu_question({'kind': 'disable', 'target': self.project_dir}))):
            return
        self.usage('button:disable')
        self.run_job(lambda: disable_project(self.project_dir), lambda answer: self.show_status(answer.get('message')),
                     self.disable_button, 'Disabling the project...')

    # ------------------------------------------ settings

    def run_settings(self, action, done, button=None, **options):
        command = dashboard_model.settings_command(self.project_dir, action, **options)
        self.settings_busy += 1
        self.refresh_settings_controls()

        def finished(answer):
            self.settings_busy -= 1
            try:
                done(answer)
            finally:
                self.refresh_settings_controls()

        self.run_job(lambda: run_json(command, SETTINGS_TIMEOUT), finished, button)

    def load_settings(self, then=None):
        def done(data):
            self.show_settings(data)
            self.refresh_local_change()
            if then:
                then()

        self.run_settings('read', done)

    def show_settings(self, data):
        ttk = self.ttk
        view = dashboard_model.settings_view(data)
        area = self.settings_area
        area.clear()
        self.settings_entries = []
        self.settings_reset = set()
        self.settings_widgets = []
        self.reset_buttons = []
        self.plan_combo = None
        self.apply_plan_button = None
        self.settings_ready = view['ok']
        self.loaded_plan = view['plan']
        self.settings_status.configure(text=view['status'])
        if not view['ok']:
            return
        self.settings_note.configure(text=view['note'])
        basic = self.stack(area.body, ttk.LabelFrame(area.body, text='Basic', padding=6), pady=(0, 8), padx=(0, 4))
        plan_row = self.stack(basic, ttk.Frame(basic))
        self.label(plan_row, 'Plan', view['planTip']).pack(side='left', padx=(0, 8))
        self.plan_names = [name for name, _label in view['plans']]
        combo = self.plan_combo = ttk.Combobox(plan_row, state='readonly', width=10,
                                               values=[label for _name, label in view['plans']])
        if view['plan'] in self.plan_names:
            combo.current(self.plan_names.index(view['plan']))
        combo.pack(side='left', padx=(0, 6))
        self.tips.add(combo, view['planTip'])
        apply_plan = self.apply_plan_button = self.button(plan_row, 'Apply plan...', None,
                                 'Shows what the plan changes (efforts, models, how often each periodic agent runs), then '
                                 'applies it after a confirmation.')
        apply_plan.configure(command=lambda: self.on_apply_plan(apply_plan))
        self.plan_notice = self.label(plan_row, '', style='Muted.TLabel')
        self.plan_notice.pack(side='left')
        self.observe_setting(combo)
        for row in view['basic']:
            self.new_settings_row(basic, row, label_width(view['basic']))
        self.stack(basic, self.label(basic, 'Changes apply the next time the runner starts.', style='Muted.TLabel'))
        advanced = self.stack(area.body, ttk.LabelFrame(area.body, text='Advanced', padding=6), pady=(0, 8), padx=(0, 4))
        for group in view['groups']:
            name = group['title'].split(' (')[0]
            head = self.stack(advanced, self.label(advanced, '', style='Bold.TLabel', cursor='hand2'), pady=(2, 2))
            inner = self.stack(advanced, ttk.Frame(advanced, padding=(12, 0, 0, 4)))
            for row in group['rows']:
                self.new_settings_row(inner, row, label_width(group['rows']))

            def fold(_event=None, name=name, head=head, inner=inner, title=group['title'], flip=True):
                if flip:
                    self.settings_folded[name] = not self.settings_folded.get(name, True)
                folded = self.settings_folded.get(name, True)
                head.configure(text=('▸ ' if folded else '▾ ') + title)
                self.show(inner, not folded)

            head.bind('<Button-1>', fold)
            fold(flip=False)
        self.refresh_settings_controls()

    def selected_plan(self):
        if self.plan_combo is not None and self.plan_combo.current() >= 0:
            return self.plan_names[self.plan_combo.current()]
        return ''

    def edit_state(self):
        plan = self.selected_plan()
        return dashboard_model.settings_edit_state(
            [(row, getter()) for row, getter in self.settings_entries], self.settings_reset,
            bool(plan and plan != self.loaded_plan), self.local_change)

    def settings_ticket_tip(self):
        state = self.edit_state()
        if state['count']:
            return 'Save your edits before committing through a ticket.'
        if not state['ticket']:
            return 'No local change of .tgma/config.json to commit.'
        return ('Files a ticket (merge:present) with the local diff of .tgma/config.json. '
                'The PR is presented, never auto merged.')

    def refresh_settings_controls(self):
        state = self.edit_state()
        count = state['count']
        ready = self.settings_ready and not self.settings_busy
        self.edits_notice.configure(text='{} unsaved edit{}'.format(count, '' if count == 1 else 's') if count else '')
        self.save_button.state(['!disabled' if ready and state['save'] else 'disabled'])
        self.ticket_button.state(['!disabled' if ready and state['ticket'] else 'disabled'])
        self.reload_button.state(['disabled' if self.settings_busy else '!disabled'])
        if self.apply_plan_button is not None:
            self.apply_plan_button.state(['!disabled' if ready and state['applyPlan'] else 'disabled'])
            self.plan_notice.configure(text='Plan not applied yet' if state['applyPlan'] else '')
        for widget in self.settings_widgets:
            widget.state(['disabled' if self.settings_busy else '!disabled'])
        for button, row, getter in self.reset_buttons:
            enabled = not self.settings_busy and dashboard_model.reset_state(row, getter())['enabled']
            button.state(['!disabled' if enabled else 'disabled'])

    def observe_setting(self, widget):
        kind = widget.winfo_class()
        if kind == 'TCheckbutton':
            variable = widget.tgma_variable
        elif kind in ('TEntry', 'TSpinbox', 'TCombobox'):
            variable = self.tkinter.StringVar(self.root, value=widget.get())
            widget.configure(textvariable=variable)
            widget.tgma_variable = variable
        else:
            for child in widget.winfo_children():
                self.observe_setting(child)
            return
        variable.trace_add('write', lambda *_args: self.refresh_settings_controls())
        self.settings_widgets.append(widget)

    def reset_setting(self, row, setter):
        self.settings_reset.add(row['key'])
        setter(dashboard_model.editor_text(row, row['default']))
        self.refresh_settings_controls()

    def on_settings_reload(self):
        state = self.edit_state()
        if (state['count'] or state['applyPlan']) and not self.ask(
                'Discard unsaved edits?', 'Reload reads the settings from disk again.'):
            return
        self.load_settings()

    def new_settings_row(self, parent, row, width):
        tkinter, ttk = self.tkinter, self.ttk
        line = self.stack(parent, ttk.Frame(parent), pady=(0, 2))
        label = self.label(line, row['label'], row['tooltip'], 'Bold.TLabel' if row['bold'] else 'TLabel', width=width)
        label.pack(side='left', padx=(0, 6))
        kind = row['editor']
        if kind == 'hours':
            widget = ttk.Frame(line)
            start = ttk.Entry(widget, width=6)
            end = ttk.Entry(widget, width=6)
            start.pack(side='left')
            self.label(widget, ' to ').pack(side='left')
            end.pack(side='left')
            for field in (start, end):
                self.tips.add(field, row['tooltip'])

            def setter(value):
                for field, text in zip((start, end), value):
                    field.delete(0, 'end')
                    field.insert(0, text)

            setter(row['shown'])
            getter = lambda: (start.get(), end.get())
            self.stack(parent, self.label(parent, 'HH:MM; both empty means always.', style='Muted.TLabel'))
        elif kind == 'switch':
            variable = tkinter.BooleanVar(self.root, value=row['shown'])
            widget = ttk.Checkbutton(line, variable=variable, width=len('Off'))  # fixed: the row never moves

            def show_word(*_args):
                widget.configure(text='On' if variable.get() else 'Off')

            show_word()
            variable.trace_add('write', show_word)
            widget.tgma_variable = variable
            getter, setter = variable.get, variable.set
        elif kind == 'choice':
            widget = ttk.Combobox(line, state='readonly', values=row['choices'], width=18)
            widget.set(row['shown'])
            getter, setter = widget.get, widget.set
        else:
            if kind == 'number':
                widget = ttk.Spinbox(line, from_=row['min'], to=row['max'], increment=row['step'], width=10)
            else:
                widget = ttk.Entry(line)

            def setter(value, widget=widget):
                widget.delete(0, 'end')
                widget.insert(0, value)

            setter(row['shown'])
            getter = widget.get
        widget.pack(side='left', fill='x' if kind in ('text', 'json') else 'none', expand=kind in ('text', 'json'))
        self.tips.add(widget, row['tooltip'])
        if row['readOnly']:
            widget.state(['disabled'])
        else:
            reset = self.button(line, 'Reset', lambda: self.reset_setting(row, setter),
                                lambda: dashboard_model.reset_state(row, getter())['tip'], side='right')
            self.reset_buttons.append((reset, row, getter))
            self.observe_setting(widget)
            reset.configure(width=6, padding=(4, 1))
        if row['defaultText']:
            self.label(line, row['defaultText'], style='Muted.TLabel').pack(side='right', padx=(6, 0))
        if row['key'] == 'pauseWhenUserActiveMinutes' and not row['defaultText']:  # Basic only, under its plain name
            self.stack(parent, self.label(parent, '0 means the runner never waits for you.', style='Muted.TLabel'))
        self.settings_entries.append((row, getter))

    def write_settings(self, button=None, **options):
        """Writes; shows the findings of the config lint first and asks to go on."""
        self.settings_status.configure(text='Working...')
        pending_plan = self.selected_plan() if 'changes' in options and self.edit_state()['applyPlan'] else ''

        def reloaded(text):
            if pending_plan and self.plan_combo is not None and pending_plan in self.plan_names:
                self.plan_combo.current(self.plan_names.index(pending_plan))
            self.settings_status.configure(text=text)

        def written(answer):
            saved, text = dashboard_model.save_result(answer)
            if not saved:
                self.settings_status.configure(text=text)
                return
            self.load_settings(lambda: reloaded(text))

        def first(answer):
            question = dashboard_model.lint_question(answer)
            if question:
                if not self.ask('The config lint reports:', question):
                    self.settings_status.configure(text='Not saved: the config lint reported findings.')
                    return
                self.run_settings('write', written, button, accept=True, **options)
                return
            written(answer)

        self.run_settings('write', first, button, **options)

    def on_settings_save(self, button):
        try:
            changes = dashboard_model.collect_settings_changes(
                [(row, getter()) for row, getter in self.settings_entries], self.settings_reset)
        except ValueError as error:
            self.settings_status.configure(text=str(error))
            return
        if not changes:
            self.settings_status.configure(text='Nothing changed.')
            return
        self.write_settings(button, changes=changes)

    def on_apply_plan(self, button):
        if self.plan_combo is None or self.plan_combo.current() < 0:
            return
        plan = self.plan_names[self.plan_combo.current()]

        def previewed(preview):
            question = dashboard_model.plan_question(preview)
            if not question['ok']:
                self.settings_status.configure(text=question['error'])
                return
            if not self.ask(question['title'], question['text']):
                return
            keep = bool(question['hand']) and self.ask(question['keepTitle'], question['keepText'])
            if self.edit_state()['count'] and not self.ask(
                    'Discard unsaved edits?', 'Applying the plan reloads the settings from disk.'):
                return
            self.write_settings(button, plan=plan, keep_modified=keep)

        self.run_settings('preview', previewed, button, plan=plan)

    def on_settings_ticket(self, button):
        if self.edit_state()['count']:
            return
        self.run_settings('ticket', lambda answer: self.settings_status.configure(
            text=dashboard_model.ticket_result(answer)), button)

    # ------------------------------------------ events

    def on_wheel(self, event):
        """Scrolls the page under the pointer."""
        try:
            widget = self.root.winfo_containing(event.x_root, event.y_root)
        except (KeyError, self.tkinter.TclError):
            return
        if event.num == 4:
            steps = -2
        elif event.num == 5:
            steps = 2
        else:
            steps = -int(event.delta / 120) * 2 if abs(event.delta) >= 120 else (-1 if event.delta > 0 else 1)
        while widget is not None:
            if widget in self.wheel_targets:
                if widget.yview() != (0.0, 1.0):
                    widget.yview_scroll(steps, 'units')
                return
            widget = widget.master

    def save_place(self):
        match = re.match(r'(\d+)x(\d+)\+(-?\d+)\+(-?\d+)', self.root.geometry())
        if not match or not self.interactive:
            return
        width, height, x, y = (int(part) for part in match.groups())
        saved = dashboard_model.with_window_geometry(dashboard_model.read_window_settings(), self.project_dir, x, y,
                                                     width, height)
        try:
            kit.write_json_atomic(dashboard_model.settings_path(), saved)
        except OSError:
            pass

    def on_close(self):
        """Closing hides the window: the tray's Settings line shows it again at once."""
        self.save_place()
        self.tips.hide()
        self.root.withdraw()

    def to_front(self):
        self.root.deiconify()
        self.root.lift()
        try:
            self.root.focus_force()
        except self.tkinter.TclError:
            pass

    def present(self):
        """Shows the window again. A hidden window keeps old data: read the flag again at once."""
        self.to_front()
        self.refresh_pause()
        self.refresh_local_change()

    def quit(self):
        if self.closed:
            return
        if self.visible():
            self.save_place()
        self.closed = True
        self.tips.hide()
        self.root.destroy()

    def on_word(self, word):
        if word == 'quit':
            self.quit()
        elif word == 'show':
            self.present()


# ---------------------------------------------------------------- modes

def run_window(project_dir, theme=''):
    """The window of a project, until 'Quit' of the tray icon. A second start shows the
    first window and ends."""
    lock_path, port_path = instance_paths(project_dir)
    lock = take_lock(lock_path)
    if lock is None:
        send_word(port_path, 'show')
        return 0
    listener = None
    try:
        tkinter = load_tk()
        root = open_root(tkinter)
        window = Dashboard(tkinter, root, project_dir, theme or system_theme())
        listener = Listener(port_path, lambda word: window.jobs.put((window.on_word, word, None)))
        window.start()
        if kit.on_mac():
            window.to_front()  # macOS opens it behind the window in use
        root.mainloop()
    finally:
        if listener is not None:
            listener.close()
        lock.close()
    return 0


def settle(root, seconds=0.3):
    """Lets Tk draw: the events of 'seconds', taken in small steps."""
    deadline = time.monotonic() + seconds
    while True:
        root.update()
        if time.monotonic() >= deadline:
            return
        time.sleep(0.02)


def smoke(project_dir, theme=''):
    """Builds the whole window without showing it and fills it with the settings."""
    tkinter = load_tk()
    root = open_root(tkinter)
    try:
        root.withdraw()
        window = Dashboard(tkinter, root, project_dir, theme or 'light', threads=False, interactive=False)
        window.refresh_pause()
        window.load_settings()
        root.update()
    finally:
        root.destroy()
    return 0


def capture(project_dir, out_dir, theme=''):
    """Saves the picture of the window in 'out_dir' and prints 'Saved <path>'. The window
    does not show on the user's desktop."""
    with window_capture.private_display():
        tkinter = load_tk()
        root = open_root(tkinter)
        try:
            window = Dashboard(tkinter, root, project_dir, theme or 'light', threads=False, interactive=False,
                               size=dashboard_model.CAPTURE_SIZE)
            window.refresh_pause()
            window.load_settings()
            root.deiconify()
            root.lift()
            settle(root, 0.8)
            path = os.path.join(out_dir, dashboard_model.CAPTURE_NAME)
            window_capture.save_window(path, root.winfo_id(), root.winfo_width(), root.winfo_height())
            print('Saved {}'.format(path))
        finally:
            root.destroy()
    return 0


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='The tgma settings window of one project.')
    parser.add_argument('--project-dir', required=True)
    parser.add_argument('--quit', action='store_true', help='Close the running window of this project.')
    parser.add_argument('--smoke', action='store_true', help='Build the window, show nothing, exit.')
    parser.add_argument('--capture-dir', default='', help='Save a PNG of the window in this folder, then exit.')
    parser.add_argument('--theme', default='', choices=('', 'light', 'dark'),
                        help='The colours: the theme of the system when omitted.')
    options = parser.parse_args(argv)
    try:
        project_dir = dashboard_data.resolve_project_dir(options.project_dir)
    except Exception as error:
        print(str(error), file=sys.stderr)
        return 1
    try:
        if options.quit:
            quit_running(project_dir)
            return 0
        if options.smoke:
            return smoke(project_dir, options.theme)
        if options.capture_dir:
            return capture(project_dir, os.path.abspath(options.capture_dir), options.theme)
        try:
            return run_window(project_dir, options.theme)
        except TkUnusable as error:
            without_tk(error, sys.argv[1:] if argv is None else list(argv))
            raise
    except (WindowUnavailable, window_capture.DisplayUnavailable) as error:
        print(str(error), file=sys.stderr)
        return 2
    except Exception as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
