"""The dashboard window of one project, the same on Windows and Linux (Tk).

    python3 dashboard.py --project-dir DIR                     the window
    python3 dashboard.py --project-dir DIR --quit              closes the window of DIR
    python3 dashboard.py --project-dir DIR --smoke             builds the window, shows nothing
    python3 dashboard.py --project-dir DIR --capture-dir OUT   one PNG per tab in OUT

One window per project: a second start shows the first one. Closing the window hides it;
'Quit' of the tray icon ends it. Its place and size are kept per project in dashboard.json
of the user's tgma folder.

What the window shows is built by dashboard_model.py as plain data; this file only draws
it. The document comes from dashboard_data.py, read in this process. Everything slow (a
read of GitHub, a button that calls GitHub, a save of the settings) runs in a worker thread
and reaches the widgets through a queue that the Tk event loop empties, so the window never
freezes and no widget is touched outside the Tk thread.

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
import sys
import threading
import time
import traceback

import dashboard_data
import dashboard_model
import notes
import tray
import usage_log
import window_capture

ON_WINDOWS = os.name == 'nt'

POLL_MILLISECONDS = 100  # how often the Tk loop takes the results of the worker threads
TIP_MILLISECONDS = 600
PRESENT_TIMEOUT = 120
TRIAGE_TIMEOUT = 60
SETTINGS_TIMEOUT = 60


class WindowUnavailable(Exception):
    """The window cannot be built on this machine: no display, or Python without Tk."""


# ---------------------------------------------------------------- work without a window

def read_document(project_dir, github=False):
    """The document of dashboard_data, read in this process."""
    return json.loads(dashboard_data.dashboard_data(project_dir, no_github=not github))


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


def list_notes(project_dir):
    return json.loads(notes.notes(project_dir, list=True))


def add_note(project_dir, text):
    try:
        return json.loads(notes.notes(project_dir, add=text))
    except Exception as error:
        return dashboard_model.failed_doc(error)


def remove_note(project_dir, note_id):
    notes.notes(project_dir, remove=note_id)
    return {'ok': True}


def log_usage(project_dir, action):
    usage_log.usage_log(project_dir, 'dashboard', action)
    return {'ok': True}


def start_terminal(skill, data, project_dir):
    """Opens a terminal that runs the interactive session that dashboard_data resolved.
    Returns the line to show."""
    folder = data.get('cwd') or project_dir
    command = None
    if data.get('ok') and data.get('exe'):
        command = tray.terminal_command(str(data['exe']), [str(part) for part in data.get('args') or []], folder)
    message = dashboard_model.launch_message(skill, data, project_dir, command)
    if message:
        if not command and data.get('ok') and data.get('exe') and os.path.isdir(folder):
            message += ' (tried: {})'.format(', '.join(name for name, _flags in tray.TERMINAL_CANDIDATES))
        return message
    try:
        tray.start_process(command, cwd=folder)
    except OSError as error:
        return 'Could not start terminal: {}'.format(error)
    return data.get('message') or 'Launched {}.'.format(skill)


def open_url(url):
    """Opens a web address in the browser. Anything else than http(s) is ignored."""
    if not dashboard_model.is_web_url(url):
        return False
    try:
        tray.open_url(url)
    except OSError:
        return False
    return True


def open_run_log(project_dir, path):
    if not dashboard_model.run_log_allowed(project_dir, path):
        return False
    try:
        tray.start_process(tray.log_command(path))
    except OSError:
        return False
    return True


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

def load_tk():
    """The tkinter module with ttk, font and messagebox loaded. Tk is loaded here and not
    when this file is imported: the model and the commands need no display."""
    try:
        tkinter = importlib.import_module('tkinter')
        for name in ('ttk', 'font', 'messagebox'):
            importlib.import_module('tkinter.' + name)
    except ImportError as error:
        raise WindowUnavailable("Python's Tk is not installed ({}): install the python3-tk package (Debian, Ubuntu); "
                                'on Windows it is part of the python.org installer.'.format(error))
    return tkinter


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
    """A frame that scrolls: 'body' takes the widgets. The labels given to wrap() follow
    the width of the frame."""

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
        self.canvas.bind('<Configure>', self.on_resize)
        self.width = 0
        self.wrapped = []
        ui.wheel_targets.add(self.canvas)

    def on_resize(self, event):
        self.width = event.width
        self.canvas.itemconfigure(self.item, width=event.width)
        self.wrapped = [(label, margin) for label, margin in self.wrapped if label.winfo_exists()]
        for label, margin in self.wrapped:
            label.configure(wraplength=max(120, event.width - margin))

    def wrap(self, label, margin=36):
        self.wrapped.append((label, margin))
        if self.width:
            label.configure(wraplength=max(120, self.width - margin))
        return label

    def clear(self):
        for child in self.body.winfo_children():
            child.destroy()
        self.wrapped = []
        self.body.tgma_rows = 0

    def offset(self):
        return self.canvas.yview()[0]

    def restore(self, offset):
        if offset:
            self.ui.root.after_idle(lambda: self.canvas.yview_moveto(offset))


class Table:
    """A list drawn on a canvas: columns, label badges in the colours of GitHub, sections
    (one of which can fold), one selected row. A click on '#' or a double click opens the
    row on GitHub."""

    PAD = 6

    def __init__(self, ui, parent, columns, hint):
        self.ui, self.columns, self.hint = ui, columns, hint
        self.sections = []
        self.selected = None
        self.folded = None  # the keys of the folded sections; None until the first data
        self.hits = []
        self.widths = []
        self.hover = None
        self.frame = ui.ttk.Frame(parent)
        self.canvas = ui.tkinter.Canvas(self.frame, background=ui.palette['panel'], highlightthickness=1,
                                        highlightbackground=ui.palette['border'], borderwidth=0, height=80)
        self.bar = ui.ttk.Scrollbar(self.frame, orient='vertical', command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.bar.set)
        self.bar.pack(side='right', fill='y')
        self.canvas.pack(side='left', fill='both', expand=True)
        self.canvas.bind('<Configure>', lambda _event: self.draw())
        self.canvas.bind('<Button-1>', self.on_click)
        self.canvas.bind('<Double-Button-1>', self.on_double_click)
        self.canvas.bind('<Motion>', self.on_motion)
        self.canvas.bind('<Leave>', self.on_leave)
        ui.wheel_targets.add(self.canvas)

    def set(self, sections):
        """Replaces the rows. The selected row (by its number) and the scroll are kept."""
        if sections == self.sections:
            return
        if self.folded is None:
            self.folded = {section.get('key') for section in sections if section.get('collapsible')}
        self.sections = sections
        if self.selected not in [row['number'] for section in sections for row in section['rows']]:
            self.selected = None
        self.draw()

    def row(self):
        for section in self.sections:
            for row in section['rows']:
                if row['number'] == self.selected:
                    return row
        return None

    def draw(self):
        ui, canvas, pad = self.ui, self.canvas, self.PAD
        palette, font, bold = ui.palette, ui.font, ui.bold
        canvas.delete('all')
        width = max(canvas.winfo_width() - 2, 200)
        line = font.metrics('linespace') + 8
        rows = [row for section in self.sections for row in section['rows']]
        widths = []
        for index, title in enumerate(self.columns):
            if index == 1:
                widths.append(0)
                continue
            wide = bold.measure(title)
            for row in rows:
                wide = max(wide, font.measure(row['cells'][index]['text']))
            widths.append(wide + 2 * pad + 4)
        widths[1] = max(80, width - sum(widths))
        total = sum(widths)
        self.widths, self.hits = widths, []
        x = 0
        for title, wide in zip(self.columns, widths):
            canvas.create_text(x + pad, line / 2, text=title, anchor='w', font=bold, fill=palette['muted'])
            x += wide
        canvas.create_line(0, line - 1, total, line - 1, fill=palette['border'])
        self.hits.append((0, line, 'header', None))
        y = line
        for section in self.sections:
            folded = section.get('collapsible') and section.get('key') in (self.folded or ())
            if section.get('title'):
                mark = ('▸ ' if folded else '▾ ') if section.get('collapsible') else ''
                canvas.create_text(pad, y + line / 2, text=mark + section['title'], anchor='w', font=bold,
                                   fill=palette['fore'])
                self.hits.append((y, y + line, 'section', section))
                y += line
            if folded:
                continue
            for row in section['rows']:
                if row['number'] == self.selected:
                    canvas.create_rectangle(0, y, total, y + line, fill=palette['select'], outline='')
                x = 0
                for index, (cell, wide) in enumerate(zip(row['cells'], widths)):
                    text = cell['text']
                    if index == 1:
                        text = dashboard_model.ellipsize(text, wide - 2 * pad, font.measure)
                    fill = palette['link'] if index == 0 else palette['fore']
                    if cell['bg'] and text:
                        canvas.create_rectangle(x + 2, y + 3, x + font.measure(text) + 2 * pad - 2, y + line - 3,
                                                fill=cell['bg'], outline='')
                        fill = cell['fg']
                    canvas.create_text(x + pad, y + line / 2, text=text, anchor='w', font=font, fill=fill)
                    x += wide
                self.hits.append((y, y + line, 'row', row))
                y += line
        canvas.configure(scrollregion=(0, 0, total, y))

    def hit(self, event):
        y = self.canvas.canvasy(event.y)
        for top, bottom, kind, item in self.hits:
            if top <= y < bottom:
                return kind, item
        return '', None

    def on_click(self, event):
        self.ui.tips.hide()
        kind, item = self.hit(event)
        if kind == 'section' and item.get('collapsible'):
            self.folded.symmetric_difference_update({item.get('key')})
            self.draw()
        elif kind == 'row':
            self.selected = item['number']
            self.draw()
            if self.widths and self.canvas.canvasx(event.x) < self.widths[0]:
                self.ui.open_url(item['url'])

    def on_double_click(self, event):
        kind, item = self.hit(event)
        if kind == 'row':
            self.ui.open_url(item['url'])

    def on_motion(self, event):
        kind, item = self.hit(event)
        key = (kind, item['number'] if kind == 'row' else None)
        if key == self.hover:
            return
        self.hover = key
        if kind == 'row':
            self.ui.tips.schedule(item['tooltip'])
        elif kind == 'header':
            self.ui.tips.schedule(self.hint)
        else:
            self.ui.tips.hide()

    def on_leave(self, _event):
        self.hover = None
        self.ui.tips.hide()


class Dashboard:
    """The window. 'threads' off runs every job at once in the Tk thread (--smoke,
    --capture-dir and the tests); 'interactive' off asks no question and logs no usage."""

    def __init__(self, tkinter, root, project_dir, theme='light', threads=True, interactive=True, size=None):
        self.tkinter, self.ttk, self.root = tkinter, tkinter.ttk, root
        self.project_dir = project_dir
        self.threads, self.interactive = threads, interactive
        self.palette = dashboard_model.PALETTES.get(theme, dashboard_model.PALETTES['light'])
        self.jobs = queue.Queue()
        self.pending = {'local': False, 'github': False}
        self.refreshes = 0
        self.github_at = None  # time.monotonic() of the last read of GitHub
        self.stale_seen = None
        self.stale_known = False
        self.last_doc = None
        self.agent_roles = None
        self.agent_widgets = {}
        self.pause_action = 'pause'
        self.present_signature = None
        self.triage_signature = None
        self.notes = []
        self.notes_signature = None
        self.notes_version = 0  # raised by each local change, so that an older list never replaces it
        self.notes_pending = None
        self.settings_entries = []
        self.settings_reset = set()
        self.settings_folded = {}
        self.plan_combo = None
        self.wheel_targets = set()
        self.loading = []
        self.ready = False
        self.closed = False
        geometry = dashboard_model.window_geometry(dashboard_model.read_window_settings(), project_dir)
        self.log_height = geometry['logHeight']
        self.log_open = False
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
        self.ready = True

    # ------------------------------------------ look

    def apply_theme(self):
        tkinter, root, palette = self.tkinter, self.root, self.palette
        back, panel, fore, muted = palette['back'], palette['panel'], palette['fore'], palette['muted']
        self.font = tkinter.font.nametofont('TkDefaultFont')
        self.bold = self.font.copy()
        self.bold.configure(weight='bold')
        self.mono = tkinter.font.nametofont('TkFixedFont')
        root.configure(background=back)
        style = self.style = tkinter.ttk.Style(root)
        style.theme_use('clam')
        style.configure('.', background=back, foreground=fore, fieldbackground=panel, bordercolor=palette['border'],
                        lightcolor=back, darkcolor=back, troughcolor=back, insertcolor=fore,
                        selectbackground=palette['select'], selectforeground=fore, focuscolor=palette['border'])
        style.configure('TButton', background=palette['button'], padding=(8, 3))
        style.map('TButton', background=[('disabled', back), ('active', palette['select'])],
                  foreground=[('disabled', muted)])
        style.configure('TNotebook', background=back, tabmargins=(2, 4, 2, 0))
        style.configure('TNotebook.Tab', background=palette['button'], padding=(8, 3))
        style.map('TNotebook.Tab', background=[('selected', panel)], foreground=[('selected', fore)])
        style.configure('Tab.TFrame', background=back)
        style.configure('Card.TFrame', background=panel, relief='solid', borderwidth=1)
        style.configure('Inner.TFrame', background=panel)
        style.configure('Muted.TLabel', foreground=muted)
        style.configure('Bold.TLabel', font=self.bold)
        style.configure('Link.TLabel', foreground=palette['link'])
        style.configure('Card.TLabel', background=panel)
        style.configure('CardBold.TLabel', background=panel, font=self.bold)
        style.configure('CardMuted.TLabel', background=panel, foreground=muted)
        style.configure('CardLink.TLabel', background=panel, foreground=palette['link'])
        style.configure('Warn.TLabel', background=panel, foreground='#d0342c', font=self.bold)
        style.configure('TLabelframe', background=back)
        style.configure('TLabelframe.Label', background=back, foreground=fore, font=self.bold)
        style.configure('TCheckbutton', background=back, indicatorbackground=panel, indicatorforeground=fore)
        style.map('TCheckbutton', background=[('active', back)], indicatorbackground=[('disabled', back)])
        for name in ('TCombobox', 'TSpinbox', 'TEntry'):
            style.configure(name, fieldbackground=panel, foreground=fore, arrowcolor=fore, background=palette['button'])
            style.map(name, fieldbackground=[('readonly', panel), ('disabled', back)],
                      foreground=[('disabled', muted)], selectbackground=[('readonly', panel)],
                      selectforeground=[('readonly', fore)])
        style.configure('Horizontal.TProgressbar', background='#3caa3c', troughcolor=palette['border'])
        style.configure('Vertical.TScrollbar', background=palette['button'], troughcolor=back, arrowcolor=fore)
        style.map('Vertical.TScrollbar', background=[('disabled', back), ('active', palette['select'])],
                  arrowcolor=[('disabled', palette['border'])])
        style.configure('TPanedwindow', background=palette['border'])
        root.option_add('*TCombobox*Listbox.background', panel)
        root.option_add('*TCombobox*Listbox.foreground', fore)
        root.option_add('*TCombobox*Listbox.selectBackground', palette['select'])
        root.option_add('*TCombobox*Listbox.selectForeground', fore)

    # ------------------------------------------ small builders

    def stack(self, parent, widget, expand=False, pady=(0, 4), padx=0, sticky='ew'):
        """Puts a widget under the previous ones of 'parent' (a grid of one column, so that
        a widget can be hidden and shown again at its place)."""
        row = getattr(parent, 'tgma_rows', 0)
        parent.tgma_rows = row + 1
        widget.grid(row=row, column=0, sticky='nsew' if expand else sticky, pady=pady, padx=padx)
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

    def link(self, parent, text, url, tip, style='Link.TLabel'):
        label = self.label(parent, text, tip, style, cursor='hand2')
        label.bind('<Button-1>', lambda _event: self.open_url(url))
        return label

    def card(self, area):
        frame = self.ttk.Frame(area.body, style='Card.TFrame', padding=8)
        return self.stack(area.body, frame, pady=(0, 8), padx=(0, 4))

    def loading_label(self, parent):
        label = self.label(parent, 'Loading GitHub data...', style='Muted.TLabel')
        self.stack(parent, label)
        self.loading.append(label)
        return label

    def set_loading(self, loading):
        for label in self.loading:
            self.show(label, loading)

    def set_text(self, widget, text):
        """Replaces the content of a read-only text box."""
        widget.configure(state='normal')
        widget.delete('1.0', 'end')
        widget.insert('1.0', text)
        widget.configure(state='disabled')

    def text_box(self, parent, height, font=None, editable=False):
        palette = self.palette
        frame = self.ttk.Frame(parent)
        box = self.tkinter.Text(frame, height=height, wrap='word', font=font or self.font, borderwidth=0,
                                highlightthickness=1, highlightbackground=palette['border'],
                                highlightcolor=palette['link'], background=palette['panel'],
                                foreground=palette['fore'], insertbackground=palette['fore'],
                                selectbackground=palette['select'], selectforeground=palette['fore'], padx=4, pady=3)
        bar = self.ttk.Scrollbar(frame, orient='vertical', command=box.yview)
        box.configure(yscrollcommand=bar.set)
        bar.pack(side='right', fill='y')
        box.pack(side='left', fill='both', expand=True)
        if not editable:
            box.configure(state='disabled')
        return frame, box

    def ask(self, title, text):
        if not self.interactive:
            return False
        return bool(self.tkinter.messagebox.askyesno(title, title + '\n\n' + text if text else title, parent=self.root))

    def show_status(self, message):
        self.status.configure(text=message or '')

    def open_url(self, url):
        if self.interactive:
            open_url(url)

    # ------------------------------------------ build

    def build(self):
        ttk = self.ttk
        outer = ttk.Frame(self.root, padding=6)
        outer.pack(fill='both', expand=True)
        self.status = self.label(outer, '', 'Status of the last interactive session launch.')
        self.status.pack(side='bottom', fill='x', pady=(4, 0))
        self.notebook = ttk.Notebook(outer)
        self.notebook.pack(fill='both', expand=True)
        self.tabs = {}
        builders = {'Agents': self.build_agents, 'PRs': self.build_prs, 'Tickets': self.build_tickets,
                    'Present': self.build_present, 'Triage': self.build_triage, 'Notes': self.build_notes,
                    'Settings': self.build_settings}
        for name in dashboard_model.TABS:
            tab = self.tabs[name] = ttk.Frame(self.notebook, padding=6)
            self.notebook.add(tab, text=name)
            builders[name](tab)
        self.notebook.bind('<<NotebookTabChanged>>', self.on_tab)
        for sequence in ('<MouseWheel>', '<Button-4>', '<Button-5>'):
            self.root.bind_all(sequence, self.on_wheel, add='+')

    def build_agents(self, tab):
        ttk = self.ttk
        bar = self.stack(tab, ttk.Frame(tab))
        self.pause_button = self.button(bar, 'Pause', self.on_pause,
                                        'Pause or resume the runner of this project (the pause flag).')
        self.run_button = self.button(bar, 'Run now', self.on_run,
                                      'Start the runner of this project once, now, through its scheduled task or timer.')
        present = self.button(bar, 'Present', None, 'Launch an interactive present session in a terminal for this project.')
        present.configure(command=lambda: self.launch('present', button=present))
        triage = self.button(bar, 'Triage', None, 'Launch an interactive triage session in a terminal for this project.')
        triage.configure(command=lambda: self.launch('triage', button=triage))
        self.state_tip = 'Current runner state for this project.'
        self.state_badge = self.tkinter.Label(bar, text='loading', background=dashboard_model.GRAY, foreground='white',
                                              font=self.bold, padx=8, pady=2)
        self.state_badge.pack(side='right')
        self.tips.add(self.state_badge, lambda: self.state_tip)
        self.run_info = self.stack(tab, self.label(tab, '', 'When the runner last started and when it starts next.',
                                                   'Muted.TLabel'))
        self.github_age = self.stack(tab, self.label(tab, dashboard_model.github_age_text(None),
                                                     lambda: self.github_age.cget('text')))
        self.loading_label(tab)
        self.paned = ttk.PanedWindow(tab, orient='vertical')
        self.stack(tab, self.paned, expand=True, pady=0)
        self.agents_area = Scrolled(self, self.paned)
        self.paned.add(self.agents_area.frame, weight=1)
        log = self.log_frame = ttk.Frame(self.paned)
        self.log_toggle = self.label(log, '▸ Runner log', 'Show or hide the last 200 lines of runner.log.',
                                     'Bold.TLabel', cursor='hand2')
        self.log_toggle.pack(side='top', fill='x', pady=(4, 2))
        self.log_toggle.bind('<Button-1>', lambda _event: self.toggle_log())
        self.log_box_frame, self.log_box = self.text_box(log, 4, self.mono)
        self.paned.add(log, weight=0)
        self.paned.bind('<ButtonRelease-1>', lambda _event: self.root.after_idle(self.on_log_divider))
        self.paned.bind('<Configure>', lambda _event: self.root.after_idle(self.place_log))

    def build_prs(self, tab):
        self.loading_label(tab)
        bar = self.stack(tab, self.ttk.Frame(tab))
        self.pr_table = Table(self, tab, dashboard_model.PR_COLUMNS,
                              'Click # or double-click a row to open on GitHub; select a row for Present selected.')
        self.button(bar, 'Open on GitHub', lambda: self.open_selected(self.pr_table, 'pull request'),
                    'Open the selected pull request on GitHub.', side='right')
        self.button(bar, 'Present selected', lambda: self.launch_selected(self.pr_table, 'present', 'pull request'),
                    'Launch an interactive present session for the selected pull request.', side='right')
        self.pr_summary = self.label(bar, 'Open PRs: 0', 'Pull requests awaiting presentation vs total open.')
        self.pr_summary.pack(side='left', fill='x', expand=True)
        self.stack(tab, self.pr_table.frame, expand=True, pady=0)

    def build_tickets(self, tab):
        self.loading_label(tab)
        bar = self.stack(tab, self.ttk.Frame(tab))
        self.ticket_table = Table(self, tab, dashboard_model.TICKET_COLUMNS,
                                  'Click # or double-click a row to open on GitHub.')
        self.button(bar, 'Open on GitHub', lambda: self.open_selected(self.ticket_table, 'ticket'),
                    'Open the selected ticket on GitHub.', side='right')
        ready = self.button(bar, 'Set ready', None,
                            'Move the selected blocked ticket back to status:ready (after confirmation).', side='right')
        ready.configure(command=lambda: self.on_set_ready(ready))
        self.button(bar, 'Triage selected', lambda: self.launch_selected(self.ticket_table, 'triage', 'ticket'),
                    'Launch an interactive triage session for the selected ticket.', side='right')
        self.ticket_summary = self.label(bar, dashboard_model.ticket_summary([]),
                                         'Counts of tickets in To triage, Runner queue, and Frozen.')
        self.ticket_summary.pack(side='left', fill='x', expand=True)
        self.stack(tab, self.ticket_table.frame, expand=True, pady=0)

    def build_present(self, tab):
        self.present_status = self.stack(tab, self.label(tab, '', 'The result of the last button.'))
        self.present_area = Scrolled(self, tab)
        self.tips.add(self.present_area.canvas, 'The pull requests that wait for your decision, with what the runner '
                                                'stored about each.')
        self.stack(tab, self.present_area.frame, expand=True, pady=0)

    def build_triage(self, tab):
        bar = self.stack(tab, self.ttk.Frame(tab))
        self.triage_filter = self.ttk.Combobox(bar, state='readonly', width=14, values=[dashboard_model.ALL_TYPES])
        self.triage_filter.current(0)
        self.triage_filter.pack(side='left', padx=(0, 8))
        self.triage_filter.bind('<<ComboboxSelected>>', lambda _event: self.on_triage_filter())
        self.tips.add(self.triage_filter, 'Show only the tickets of one type.')
        self.triage_counts = self.label(bar, '', 'How many tickets are in each merge lane (auto: the runner merges '
                                                 'when green; present: you accept it).')
        self.triage_counts.pack(side='left', padx=(0, 8))
        self.triage_status = self.label(bar, '', 'The result of the last button.')
        self.triage_status.pack(side='left', fill='x', expand=True)
        self.triage_area = Scrolled(self, tab)
        self.tips.add(self.triage_area.canvas, 'The tickets that wait for your decision: proposed, to discuss, without '
                                               'status, and accepted ones not split yet.')
        self.stack(tab, self.triage_area.frame, expand=True, pady=0)

    def build_notes(self, tab):
        frame, self.notes_entry = self.text_box(tab, 4, editable=True)
        self.stack(tab, frame)
        self.tips.add(self.notes_entry, 'A note or feedback for the designer. Enter sends it, Shift+Enter adds a new line.')
        self.notes_entry.bind('<Return>', self.on_notes_enter)
        self.notes_entry.bind('<KP_Enter>', self.on_notes_enter)
        self.notes_entry.bind('<Shift-Return>', lambda _event: None)
        self.notes_status = self.stack(tab, self.label(tab, '', 'The result of the last note action.'))
        self.notes_area = Scrolled(self, tab)
        self.tips.add(self.notes_area.canvas, 'The notes the designer has not turned into tickets yet, newest first.')
        self.stack(tab, self.notes_area.frame, expand=True, pady=0)
        self.show_notes([], force=True)

    def build_settings(self, tab):
        self.settings_note = self.stack(tab, self.label(tab, '', style='Muted.TLabel', wraplength=560))
        bar = self.stack(tab, self.ttk.Frame(tab))
        save = self.button(bar, 'Save', None, 'Validates the changes against the settings schema, runs the config lint, '
                                              'and writes .tgma/config.json here (local, not committed).')
        save.configure(command=lambda: self.on_settings_save(save))
        ticket = self.button(bar, 'Commit through a ticket', None,
                             'Files a ticket (merge:present) with the local diff of .tgma/config.json, so a PR commits it. '
                             'The PR is presented, never auto merged.')
        ticket.configure(command=lambda: self.on_settings_ticket(ticket))
        self.button(bar, 'Reload', lambda: self.load_settings(),
                    'Reads .tgma/config.json again and drops unsaved edits.')
        self.settings_status = self.stack(tab, self.label(tab, '', wraplength=560))
        self.settings_area = Scrolled(self, tab)
        self.stack(tab, self.settings_area.frame, expand=True, pady=0)
        tab.bind('<Configure>', lambda event: (self.settings_note.configure(wraplength=max(200, event.width - 20)),
                                               self.settings_status.configure(wraplength=max(200, event.width - 20))))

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
        self.pump()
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

    # ------------------------------------------ refresh

    def refresh(self, with_github):
        """Two channels that do not wait for each other: the local data (files, fast) and
        the GitHub data (slow)."""
        self.fetch('local')
        if with_github:
            self.fetch('github')

    def fetch(self, channel):
        if self.pending[channel]:
            return
        self.pending[channel] = True
        github = channel == 'github'
        self.run_job(lambda: read_document(self.project_dir, github), lambda doc: self.on_document(channel, doc))

    def on_document(self, channel, doc):
        self.pending[channel] = False
        if 'generatedAt' not in doc:
            if sys.stderr is not None:
                print('The dashboard data could not be read: {}'.format(doc.get('message')), file=sys.stderr)
            if channel == 'local':
                self.run_info.configure(text='Data unavailable: see the error output.')
            else:
                self.set_loading(False)
            return
        if channel == 'local':
            self.apply_local(doc)
        else:
            self.set_loading(False)
            self.github_at = time.monotonic()
            self.update_github_age()
            self.apply_github(doc)

    def your_turn_marked_stale(self):
        """True once per change of the your-turn-stale marker that a present or triage
        action writes: the GitHub data is then read without waiting."""
        try:
            changed_at = os.stat(kit.project_path(self.project_dir, 'state', 'your-turn-stale')).st_mtime
        except OSError:
            changed_at = None
        changed = self.stale_known and changed_at != self.stale_seen
        self.stale_seen, self.stale_known = changed_at, True
        return changed

    def visible(self):
        return self.root.state() != 'withdrawn'

    def tick(self):
        if self.closed:
            return
        if self.visible():
            self.refreshes += 1
            self.refresh(self.refreshes % dashboard_model.GITHUB_EVERY == 0 or self.your_turn_marked_stale())
            self.fetch_notes()
            self.update_github_age()
        self.root.after(dashboard_model.REFRESH_SECONDS * 1000, self.tick)

    def update_github_age(self):
        if self.github_at is not None:
            self.github_age.configure(text=dashboard_model.github_age_text(time.monotonic() - self.github_at))

    def start(self):
        """The first reads, then one refresh every REFRESH_SECONDS."""
        self.set_loading(True)
        self.your_turn_marked_stale()
        self.refresh(True)
        self.fetch_notes()
        self.load_settings()
        self.root.after(POLL_MILLISECONDS, self.poll)
        self.root.after(dashboard_model.REFRESH_SECONDS * 1000, self.tick)

    # ------------------------------------------ agents tab

    def apply_local(self, doc):
        head = dashboard_model.header(doc)
        if head:
            self.run_info.configure(text=head['runInfo'])
            self.pause_action = head['pauseAction']
            self.pause_button.configure(text=head['pauseLabel'])
            self.run_button.state(['!disabled'] if head['runEnabled'] else ['disabled'])
            self.state_badge.configure(text=head['state'], background=head['stateColor'])
            self.state_tip = head['stateTip']
        self.update_agents(dashboard_model.agent_rows(doc))
        text = dashboard_model.log_text(doc)
        if text != self.log_box.get('1.0', 'end-1c'):
            self.set_text(self.log_box, text)
            self.log_box.see('end')

    def update_agents(self, rows):
        roles = [row['role'] for row in rows]
        if roles != self.agent_roles:
            self.agent_roles = roles
            self.agents_area.clear()
            self.agent_widgets = {row['role']: self.new_agent_row() for row in rows}
        for row in rows:
            self.update_agent_row(self.agent_widgets[row['role']], row)

    def new_agent_row(self):
        area = self.agents_area
        box = self.stack(area.body, self.ttk.Frame(area.body), pady=(0, 8))
        widgets = {'row': {}, 'box': box}
        tip = lambda: widgets['row'].get('tooltip', '')  # noqa: E731
        head = self.stack(box, self.ttk.Frame(box), pady=0)
        widgets['dot'] = self.tkinter.Label(head, text='●', background=self.palette['back'], borderwidth=0, padx=0, pady=0)
        widgets['dot'].pack(side='left')
        widgets['role'] = self.label(head, '', 'The agent and its state: working, idle, paused, stopped (an error) or '
                                               'never run.', 'Bold.TLabel')
        widgets['role'].pack(side='left', padx=(4, 0))
        widgets['state'] = self.label(head, '', tip)
        widgets['state'].pack(side='left')
        widgets['ticket'] = self.label(head, '', 'The ticket this agent works on. Click to open it on GitHub.',
                                       'Link.TLabel', cursor='hand2')
        widgets['ticket'].pack(side='left', padx=(8, 0))
        widgets['ticket'].bind('<Button-1>', lambda _event: self.open_url(widgets['row'].get('ticketUrl')))
        widgets['run'] = self.ttk.Button(head, command=lambda: self.on_run_agent(widgets['row']['role']))
        self.tips.add(widgets['run'], 'Ask the runner to run this agent at its next step, whatever its thresholds say.')
        progress = widgets['progress'] = self.stack(box, self.ttk.Frame(box), pady=(2, 0))
        widgets['bar'] = self.ttk.Progressbar(progress, maximum=1000, length=220)
        widgets['bar'].pack(side='left')
        widgets['turns'] = self.label(progress, '', 'Turns spent out of the turn limit, and the time since the agent '
                                                    'started.')
        widgets['turns'].pack(side='left', padx=(8, 0))
        self.tips.add(widgets['bar'], 'Turns spent out of the turn limit, and the time since the agent started.')
        widgets['detail'] = self.stack(box, area.wrap(self.label(
            box, '', lambda: widgets['row'].get('detailTip', ''), 'Muted.TLabel')), pady=0)
        widgets['schedule'] = self.stack(box, area.wrap(self.label(box, '', 'When this agent runs next.')), pady=0)
        widgets['last'] = self.stack(box, self.label(box, '', lambda: widgets['row'].get('lastTip', '')), pady=0,
                                     sticky='w')
        widgets['last'].bind('<Button-1>', lambda _event: self.open_log(widgets['row'].get('lastLog')))
        return widgets

    def update_agent_row(self, widgets, row):
        if widgets['row'] == row:
            return
        widgets['row'] = row
        widgets['dot'].configure(foreground=row['dotColor'])
        widgets['role'].configure(text=row['role'])
        widgets['state'].configure(text=': ' + row['stateText'])
        widgets['ticket'].configure(text=row['ticketText'])
        run_now = row['runNow']
        if run_now:
            widgets['run'].configure(text=run_now['text'])
            widgets['run'].state(['!disabled'] if run_now['enabled'] else ['disabled'])
            widgets['run'].pack(side='right', padx=(8, 4))
        else:
            widgets['run'].pack_forget()
        progress = row['progress']
        self.show(widgets['progress'], bool(progress))
        if progress:
            widgets['bar'].configure(value=int(progress['fraction'] * 1000))
            widgets['turns'].configure(text=progress['text'])
        widgets['detail'].configure(text=row['detail'])
        self.show(widgets['detail'], bool(row['detail']))
        widgets['schedule'].configure(text=row['schedule'])
        self.show(widgets['schedule'], bool(row['schedule']))
        linked = bool(row['lastLog'])
        widgets['last'].configure(text=row['lastText'], style='Link.TLabel' if linked else 'Muted.TLabel',
                                  cursor='hand2' if linked else '')
        self.show(widgets['last'], bool(row['lastText']))

    def open_log(self, path):
        if self.interactive and path:
            open_run_log(self.project_dir, path)

    def toggle_log(self):
        self.log_open = not self.log_open
        self.log_toggle.configure(text=('▾ ' if self.log_open else '▸ ') + 'Runner log')
        if self.log_open:
            self.log_box_frame.pack(side='top', fill='both', expand=True)
            self.log_box.see('end')
        else:
            self.log_box_frame.pack_forget()
        self.root.after_idle(self.place_log)

    def place_log(self):
        """Puts the divider where the log has its height, or at the bottom when it is folded."""
        total = self.paned.winfo_height()
        if total <= 1:
            return
        closed = self.log_toggle.winfo_reqheight() + 16
        height = max(dashboard_model.LOG_MIN_HEIGHT, min(self.log_height, total - 80)) if self.log_open else closed
        try:
            self.paned.sashpos(0, max(0, total - height))
        except self.tkinter.TclError:
            pass

    def on_log_divider(self):
        """The user moved the divider: remember the height of the open log."""
        if self.log_open:
            height = self.paned.winfo_height() - self.paned.sashpos(0)
            if height > dashboard_model.LOG_MIN_HEIGHT:
                self.log_height = height
        else:
            self.place_log()

    def run_action(self, action, button, status):
        self.usage('button:' + action)

        def done(answer):
            self.run_info.configure(text=answer.get('message') or '')
            self.show_status('')
            if action != 'run':
                self.refresh(False)

        self.run_job(lambda: tray.invoke_data_action(action, project_dir=self.project_dir), done, button, status)

    def on_run_agent(self, role):
        self.usage('button:run-agent-' + role)

        def done(answer):
            self.show_status(answer.get('message') or '')
            self.refresh(False)

        self.run_job(lambda: tray.request_agent_run(self.project_dir, role), done,
                     status='Asking for a run of the {}...'.format(role))

    def on_pause(self):
        self.run_action(self.pause_action, self.pause_button, 'Working...')

    def on_run(self):
        self.run_action('run', self.run_button, 'Starting the runner...')

    def launch(self, skill, number='', button=None):
        self.usage('button:session-' + skill)
        self.run_job(lambda: tray.invoke_data_action('interactive', skill, str(number or ''), self.project_dir),
                     lambda data: self.show_status(start_terminal(skill, data, self.project_dir)),
                     button, 'Preparing the {} session...'.format(skill))

    # ------------------------------------------ lists

    def apply_github(self, doc):
        if not doc.get('yourTurn'):
            error = dashboard_model.github_error(doc)
            if error:
                self.github_age.configure(text=error)
            return
        self.last_doc = doc
        for name, text in dashboard_model.tab_labels(doc).items():
            self.notebook.tab(self.tabs[name], text=text)
        self.pr_summary.configure(text=dashboard_model.pr_summary(doc))
        self.pr_table.set([{'key': 'prs', 'title': '', 'collapsible': False, 'rows': dashboard_model.pr_rows(doc)}])
        sections = dashboard_model.ticket_sections(doc)
        self.ticket_summary.configure(text=dashboard_model.ticket_summary(sections))
        self.ticket_table.set(sections)
        self.update_triage(doc)
        self.update_present(doc)

    def launch_selected(self, table, skill, noun):
        row = table.row()
        if not row:
            self.show_status('Select a {} first.'.format(noun))
            return
        self.launch(skill, row['number'])

    def open_selected(self, table, noun):
        row = table.row()
        if not row:
            self.show_status('Select a {} first.'.format(noun))
            return
        self.open_url(row['url'])

    def on_set_ready(self, button):
        row = self.ticket_table.row()
        refusal = dashboard_model.set_ready_refusal(row)
        if refusal:
            self.show_status(refusal)
            return
        if not self.ask(dashboard_model.set_ready_question(row), ''):
            return

        def done(answer):
            self.show_status(answer.get('message') or '')
            if answer.get('ok'):
                self.refresh(True)

        number = str(row['number'])
        self.run_job(lambda: tray.invoke_data_action('set-ready', number=number, project_dir=self.project_dir), done,
                     button, 'Setting #{} ready...'.format(number))

    # ------------------------------------------ present tab

    def update_present(self, doc):
        signature = dashboard_model.present_signature(doc)
        if signature == self.present_signature:
            return
        self.present_signature = signature
        area = self.present_area
        area.clear()
        cards = dashboard_model.present_cards(doc)
        for card in cards:
            self.new_present_card(area, card)
        if not cards:
            self.stack(area.body, self.label(area.body, dashboard_model.NO_PRESENT))

    def new_present_card(self, area, card):
        frame = self.card(area)
        if card['links']:
            links = self.stack(frame, self.ttk.Frame(frame, style='Inner.TFrame'))
            for index, item in enumerate(card['links']):
                self.link(links, item['text'], item['url'], item['tip'], 'CardLink.TLabel').pack(
                    side='left', padx=(0, 12))
                if index == 0:
                    area.wrap(links.winfo_children()[0], 140)
        for line in card['lines']:
            self.stack(frame, area.wrap(self.label(frame, line['text'], line['tip'],
                                                   'CardMuted.TLabel' if line['dim'] else 'Card.TLabel'), 60))
        state = {'asked': '', 'open': False}
        sensitive = card['sensitive']
        if sensitive:
            self.stack(frame, area.wrap(self.label(frame, sensitive['text'], sensitive['tip'], 'Warn.TLabel'), 60))
            holder = self.stack(frame, self.ttk.Frame(frame, style='Inner.TFrame'))
            diff_frame, diff_box = self.text_box(frame, 9, self.mono)
            self.stack(frame, diff_frame)
            self.show(diff_frame, False)
            diff = self.button(holder, sensitive['button'], None, sensitive['buttonTip'])
            diff.configure(command=lambda: self.on_present_diff(card, diff, diff_frame, diff_box))
        if len(card['buttons']) > 1:
            hint = self.stack(frame, area.wrap(self.label(frame, card['hint'], 'What the text box below is for.',
                                                          'CardMuted.TLabel'), 60))
            entry = self.stack(frame, self.ttk.Entry(frame))
            entry.insert(0, card['text'])
            self.tips.add(entry, 'The feedback of Iterate, or the reason of Restart or Refuse.')
            self.show(entry, False)
            self.show(hint, bool(card['hint']))
        else:
            hint = entry = None
        row = self.stack(frame, self.ttk.Frame(frame, style='Inner.TFrame'), pady=(4, 0))
        for item in card['buttons']:
            button = self.button(row, item['text'], None, item['tip'])
            button.configure(command=lambda b=button, name=item['action']: self.on_present_button(
                card, name, b, entry, hint, state))
        return frame

    def run_present(self, card, action, done, button=None, text='', confirm=''):
        self.usage('button:present-' + action)
        self.present_status.configure(text='Working...')
        command = dashboard_model.present_command(self.project_dir, card['number'], card['head'], action, text, confirm)
        self.run_job(lambda: run_json(command, PRESENT_TIMEOUT), done, button)

    def on_present_button(self, card, name, button, entry, hint, state):
        if name == 'open':
            self.open_url(card['url'])
            return
        if dashboard_model.present_click(name, state['open'], state['asked']) == 'ask':
            # The first click opens the text box (feedback or reason); the next one sends it.
            state.update(asked=name, open=True)
            hint.configure(text=dashboard_model.PRESENT_HINTS[name])
            self.show(hint, True)
            self.show(entry, True)
            entry.focus_set()
            return

        def finished(answer):
            self.present_status.configure(text=answer.get('message') or '')
            if dashboard_model.present_reloads(answer):
                self.present_signature = None
                self.refresh(True)

        def first(answer):
            if name == 'accept' and answer.get('needsConfirmation'):
                title, text, files = dashboard_model.sensitive_question(card['number'], answer)
                if not self.ask(title, text):
                    self.present_status.configure(text='Not accepted.')
                    return
                self.run_present(card, 'accept', finished, button, '', files)
                return
            finished(answer)

        self.run_present(card, name, first, button, entry.get().strip())

    def on_present_diff(self, card, button, frame, box):
        def done(answer):
            if not answer.get('ok'):
                self.present_status.configure(text=answer.get('message') or '')
                if answer.get('stale'):
                    self.present_signature = None
                    self.refresh(True)
                return
            self.present_status.configure(text='')
            self.set_text(box, dashboard_model.sensitive_diff_text(answer))
            self.show(frame, True)

        self.run_present(card, 'sensitive', done, button)

    # ------------------------------------------ triage tab

    def on_triage_filter(self):
        if self.last_doc:
            self.update_triage(self.last_doc)

    def update_triage(self, doc):
        """Rebuilt only when the tickets or the filter change, so that a typed text is never lost."""
        view = dashboard_model.triage_view(doc, self.triage_filter.get())
        signature = dashboard_model.triage_signature(doc, view['chosen'])
        if signature == self.triage_signature:
            return
        self.triage_signature = signature
        self.triage_filter.configure(values=view['types'])
        self.triage_filter.set(view['chosen'])
        self.triage_counts.configure(text=view['counts'])
        area = self.triage_area
        area.clear()
        for card in view['cards']:
            self.new_triage_card(area, card)

    def new_triage_card(self, area, card):
        ttk = self.ttk
        frame = self.card(area)
        self.stack(frame, area.wrap(self.link(frame, card['title'], card['url'], card['titleTip'], 'CardLink.TLabel'), 60),
                   sticky='w')
        self.stack(frame, area.wrap(self.label(frame, card['meta'], card['metaTip'], 'CardMuted.TLabel'), 60))
        body = self.stack(frame, area.wrap(self.label(frame, card['bodyHead'], 'The first lines of the ticket body.',
                                                      'Card.TLabel'), 60))
        self.show(body, bool(card['bodyHead']))
        if card['bodyMore']:
            more = ttk.Button(frame, text='more')
            self.tips.add(more, 'Show the whole body, or fold it back.')

            def toggle():
                opened = more.cget('text') == 'more'
                body.configure(text=card['body'] if opened else card['bodyHead'])
                more.configure(text='less' if opened else 'more')

            more.configure(command=toggle)
            self.stack(frame, more, sticky='w')
        if card['note']:
            self.stack(frame, area.wrap(self.label(frame, card['note'], card['noteTip'], 'Card.TLabel'), 60))
        if not card['decide']:
            return frame
        line = self.stack(frame, ttk.Frame(frame, style='Inner.TFrame'))
        self.label(line, 'question or reason', style='CardMuted.TLabel').pack(side='left', padx=(0, 6))
        entry = ttk.Entry(line)
        entry.pack(side='left', fill='x', expand=True)
        self.tips.add(entry, 'The question for Discuss, or the reason for Refuse.')
        row = self.stack(frame, ttk.Frame(frame, style='Inner.TFrame'), pady=(4, 0))
        for item in card['buttons']:
            button = self.button(row, item['text'], None, item['tip'])
            button.configure(command=lambda b=button, name=item['action']: self.run_triage(
                b, card['number'], name, dashboard_model.triage_text(name, entry.get())))
        for picker in card['pickers']:
            combo = ttk.Combobox(row, state='readonly', width=9, values=[picker['label']] + picker['choices'])
            combo.current(0)
            combo.pack(side='left', padx=(0, 4))
            self.tips.add(combo, picker['tip'])
            combo.bind('<<ComboboxSelected>>', lambda _event, c=combo, name=picker['name']: self.on_triage_pick(
                c, card['number'], name))
        return frame

    def on_triage_pick(self, combo, number, name):
        if combo.current() > 0:
            self.run_triage(combo, number, name, '', combo.get())

    def run_triage(self, control, number, name, text='', value=''):
        self.usage('button:triage-' + name)

        def done(answer):
            self.triage_status.configure(text=answer.get('message') or '')
            if answer.get('ok'):
                self.triage_signature = None
                self.refresh(True)

        self.triage_status.configure(text='Working...')
        command = dashboard_model.triage_command(self.project_dir, number, name, text, value)
        self.run_job(lambda: run_json(command, TRIAGE_TIMEOUT), done, control)

    # ------------------------------------------ notes tab

    def on_notes_enter(self, _event):
        text = self.notes_entry.get('1.0', 'end-1c').strip()
        if text:
            self.notes_entry.delete('1.0', 'end')
            self.add_note(text)
        return 'break'

    def add_note(self, text):
        self.notes_version += 1
        self.notes_status.configure(text='Working...')

        def done(answer):
            if not answer.get('id'):
                if not self.notes_entry.get('1.0', 'end-1c'):
                    self.notes_entry.insert('1.0', text)
                self.notes_status.configure(text=dashboard_model.note_error(answer))
                return
            self.notes_status.configure(text='')
            self.notes_version += 1
            self.show_notes([answer] + self.notes)

        self.run_job(lambda: add_note(self.project_dir, text), done)

    def delete_note(self, button, note_id):
        self.notes_version += 1
        self.show_notes([note for note in self.notes if note.get('id') != note_id])
        # A removal answers nothing: the list read back shows whether it worked.
        self.run_job(lambda: remove_note(self.project_dir, note_id), lambda _answer: self.fetch_notes(), button)

    def fetch_notes(self):
        """Reads the local notes store: no call to GitHub, and never replaces a newer local change."""
        version = self.notes_version
        if self.notes_pending == version:
            return
        self.notes_pending = version

        def done(found):
            if self.notes_pending == version:
                self.notes_pending = None
            if version == self.notes_version and isinstance(found, list):
                self.show_notes(found)

        self.run_job(lambda: list_notes(self.project_dir), done)

    def show_notes(self, found, force=False):
        """Rebuilt only when the notes change; the typed text lives in its own box and the scroll is kept."""
        self.notes = found
        rows = dashboard_model.note_rows(found)
        if rows == self.notes_signature and not force:
            return
        self.notes_signature = rows
        area = self.notes_area
        offset = area.offset()
        area.clear()
        for row in rows:
            frame = self.card(area)
            head = self.stack(frame, self.ttk.Frame(frame, style='Inner.TFrame'))
            self.label(head, row['time'], 'When the note was written.', 'CardMuted.TLabel').pack(side='left')
            delete = self.button(head, 'Delete', None, 'Remove this note.', side='right')
            delete.configure(command=lambda b=delete, note_id=row['id']: self.delete_note(b, note_id))
            self.stack(frame, area.wrap(self.label(frame, row['text'], style='Card.TLabel'), 60))
        if not rows:
            self.stack(area.body, self.label(area.body, dashboard_model.NO_NOTES))
        area.restore(offset)

    # ------------------------------------------ settings tab

    def run_settings(self, action, done, button=None, **options):
        command = dashboard_model.settings_command(self.project_dir, action, **options)
        self.run_job(lambda: run_json(command, SETTINGS_TIMEOUT), done, button)

    def load_settings(self, then=None):
        def done(data):
            self.show_settings(data)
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
        self.plan_combo = None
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
        apply_plan = self.button(plan_row, 'Apply plan...', None,
                                 'Shows what the plan changes (efforts, models, how often each periodic agent runs), then '
                                 'applies it after a confirmation.')
        apply_plan.configure(command=lambda: self.on_apply_plan(apply_plan))
        for row in view['basic']:
            self.new_settings_row(basic, row, label_width(view['basic']))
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

    def new_settings_row(self, parent, row, width):
        tkinter, ttk = self.tkinter, self.ttk
        line = self.stack(parent, ttk.Frame(parent), pady=(0, 2))
        label = self.label(line, row['label'], row['tooltip'], 'Bold.TLabel' if row['bold'] else 'TLabel', width=width)
        label.pack(side='left', padx=(0, 6))
        kind = row['editor']
        if kind == 'switch':
            variable = tkinter.BooleanVar(self.root, value=row['shown'])
            widget = ttk.Checkbutton(line, variable=variable)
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
            reset = self.button(line, 'Reset', lambda: (setter(dashboard_model.editor_text(row, row['default'])),
                                                        self.settings_reset.add(row['key'])),
                                row['resetTip'], side='right')
            reset.configure(width=6, padding=(4, 1))
        if row['defaultText']:
            self.label(line, row['defaultText'], style='Muted.TLabel').pack(side='right', padx=(6, 0))
        self.settings_entries.append((row, getter))

    def write_settings(self, button=None, **options):
        """Writes; shows the findings of the config lint first and asks to go on."""
        self.settings_status.configure(text='Working...')

        def written(answer):
            saved, text = dashboard_model.save_result(answer)
            if not saved:
                self.settings_status.configure(text=text)
                return
            self.load_settings(lambda: self.settings_status.configure(text=text))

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
            self.write_settings(button, plan=plan, keep_modified=keep)

        self.run_settings('preview', previewed, button, plan=plan)

    def on_settings_ticket(self, button):
        self.run_settings('ticket', lambda answer: self.settings_status.configure(
            text=dashboard_model.ticket_result(answer)), button)

    # ------------------------------------------ events

    def on_tab(self, _event):
        if self.ready:
            index = self.notebook.index('current')
            if index < len(dashboard_model.TABS):
                self.usage('tab:' + dashboard_model.TABS[index])

    def on_wheel(self, event):
        """Scrolls the list or the page under the pointer."""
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
            if isinstance(widget, self.tkinter.Text):
                return  # a text box scrolls by itself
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
                                                     width, height, self.log_height)
        try:
            kit.write_json_atomic(dashboard_model.settings_path(), saved)
        except OSError:
            pass

    def on_close(self):
        """Closing hides the window: the tray icon shows it again at once."""
        self.save_place()
        self.tips.hide()
        self.root.withdraw()

    def present(self):
        """Shows the window again. A hidden dashboard keeps old data: read it again at once."""
        self.root.deiconify()
        self.root.lift()
        try:
            self.root.focus_force()
        except self.tkinter.TclError:
            pass
        self.refresh(True)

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
    """Builds the whole window without showing it and fills it with the local data."""
    tkinter = load_tk()
    root = open_root(tkinter)
    try:
        root.withdraw()
        window = Dashboard(tkinter, root, project_dir, theme or 'light', threads=False, interactive=False)
        window.apply_local(read_document(project_dir))
        window.show_notes(dashboard_model.SAMPLE_NOTES)
        window.load_settings()
        root.update()
    finally:
        root.destroy()
    return 0


def capture(project_dir, out_dir, theme=''):
    """Saves one PNG per tab in 'out_dir' and prints 'Saved <path>' for each. The window
    does not show on the user's desktop."""
    with window_capture.private_display():
        tkinter = load_tk()
        root = open_root(tkinter)
        try:
            window = Dashboard(tkinter, root, project_dir, theme or 'light', threads=False, interactive=False,
                               size=dashboard_model.CAPTURE_SIZE)
            window.apply_local(read_document(project_dir))
            window.on_document('github', read_document(project_dir, github=True))
            window.show_notes(dashboard_model.SAMPLE_NOTES)
            window.load_settings()
            root.deiconify()
            root.lift()
            settle(root, 0.8)
            for index in range(len(dashboard_model.TABS)):
                window.notebook.select(index)
                settle(root, 0.4)
                path = os.path.join(out_dir, dashboard_model.capture_name(window.notebook.tab(index, 'text')))
                window_capture.save_window(path, root.winfo_id(), root.winfo_width(), root.winfo_height())
                print('Saved {}'.format(path))
        finally:
            root.destroy()
    return 0


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='The tgma dashboard window of one project.')
    parser.add_argument('--project-dir', required=True)
    parser.add_argument('--quit', action='store_true', help='Close the running window of this project.')
    parser.add_argument('--smoke', action='store_true', help='Build the window, show nothing, exit.')
    parser.add_argument('--capture-dir', default='', help='Save one PNG per tab in this folder, then exit.')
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
        return run_window(project_dir, options.theme)
    except (WindowUnavailable, window_capture.DisplayUnavailable) as error:
        print(str(error), file=sys.stderr)
        return 2
    except Exception as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
