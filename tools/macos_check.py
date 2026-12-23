"""Checks on a real Mac what the unit tests only imitate: the launchd jobs, the icon of the menu
bar, its menu and clicks, the settings window, the terminal, the notifications and the keep-awake.

  python3 tools/macos_check.py [--pictures <folder>]

It works on a temporary project of its own, in the desktop session of the user, and removes
its jobs at the end. The full-tests workflow, and release-check on a
release candidate, run it on GitHub's Mac. --pictures keeps
screenshots of the menu bar, the open menu and the settings window.

Not checked: a ticket run by an agent, which needs the user's accounts, and a real login.
"""
import argparse
import contextlib
import ctypes
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'plugin', 'scripts'))

import dashboard  # noqa: E402  (needs the path above)
import kit  # noqa: E402
import launchd  # noqa: E402
import notify  # noqa: E402
import project_registry  # noqa: E402
import register_runner  # noqa: E402
import runner_quota_sleep  # noqa: E402
import start_runner  # noqa: E402
import start_tray  # noqa: E402
import tray  # noqa: E402
import tray_icon_macos  # noqa: E402

WAIT_SECONDS = 30


def wait_for(what, test, seconds=WAIT_SECONDS):
    end = time.monotonic() + seconds
    while not test():
        if time.monotonic() > end:
            raise AssertionError('Not seen after {} s: {}'.format(seconds, what))
        time.sleep(0.2)


def expect(what, value, wanted=True):
    if value != wanted:
        raise AssertionError('{}: {!r}, not {!r}'.format(what, value, wanted))


def front_pid():
    """The process id of the application in front, or ''."""
    name = kit.run(['lsappinfo', 'front']).out.strip()
    found = re.search(r'\d+', kit.run(['lsappinfo', 'info', '-only', 'pid', name]).out)
    return found.group() if found else ''


def click_mouse(x, y):
    """A click of the mouse at a point counted from the top left of the screen."""
    library = ctypes.CDLL('/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices')
    point = tray_icon_macos.Size  # two numbers, as a CGPoint
    library.CGEventCreateMouseEvent.restype = ctypes.c_void_p
    library.CGEventCreateMouseEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint32, point, ctypes.c_uint32]
    library.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
    for kind in (5, 1, 2):  # moved, left button down, left button up
        library.CGEventPost(0, library.CGEventCreateMouseEvent(None, kind, point(x, y), 0))
        time.sleep(0.1)


class Check:
    def __init__(self, project, pictures):
        self.project = project
        self.pictures = pictures
        self.state = kit.state_dir(project)
        self.tray_label = start_tray.get_logon_job(project)
        self.runner_label = register_runner.get_runner_unit_name(project)

    def picture(self, name):
        if self.pictures:
            path = os.path.join(self.pictures, name + '.png')
            done = kit.run(['screencapture', '-x', path])
            print('    picture {}: {}'.format(name, 'ok' if os.path.isfile(path) else (done.err or done.out).strip()))

    def tray_running(self):
        return start_tray.test_tray_running(self.project)

    # ------------------------------------------------ the checks, in this order

    def check_runner_schedule(self):
        """The job starts the runner at once, and the runner outlives the job."""
        with contextlib.redirect_stdout(io.StringIO()):
            register_runner.register(self.project, 15)
        schedule = project_registry.get_runner_schedule(self.project)
        expect('registered and active', (schedule['registered'], schedule['active'], schedule['every']), (True, True, 15))
        expect('runner of the job', register_runner.get_schedule(self.project)['runner'],
               os.path.join(kit.SCRIPTS_DIR, 'runner.py'))
        log = os.path.join(self.state, 'runner-start.log')
        wait_for('the output of the runner started by launchd', lambda: os.path.isfile(log))
        wait_for('the end of the runner', lambda: not start_runner.is_running(self.project), 120)
        # Registering again replaces the job.
        with contextlib.redirect_stdout(io.StringIO()):
            register_runner.register(self.project, 30)
        expect('new interval', project_registry.get_runner_schedule(self.project)['every'], 30)
        wait_for('the end of the second runner', lambda: not start_runner.is_running(self.project), 120)
        print('    runner output: ' + (kit.read_text(log) or '').strip()[-300:].replace('\n', ' / '))

    def check_runner_removed(self):
        with contextlib.redirect_stdout(io.StringIO()):
            register_runner.register(self.project, unregister=True)
        expect('job loaded', launchd.is_loaded(self.runner_label), False)
        expect('registered', project_registry.get_runner_schedule(self.project)['registered'], False)

    def check_tray_start(self):
        lines = start_tray.start_tray(self.project, at_logon=True)
        expect('last line', lines[-1], 'Started the tray.')
        self.wait_for_tray(1)
        expect('second start', start_tray.start_tray(self.project), ['The tray is already running.'])
        self.picture('menu-bar')
        self.quit_tray()

    def wait_for_tray(self, starts):
        """Waits for the start number 'starts' in the log, then for the tray to be at work: a
        tray that starts removes a quit marker left before it."""
        log = os.path.join(self.state, 'tray.log')
        wait_for('the tray', self.tray_running)
        wait_for('its first log line', lambda: (kit.read_text(log) or '').count('Tray started') >= starts)
        time.sleep(5)  # it reads its data, and must survive it
        expect('still running', self.tray_running())

    def quit_tray(self):
        kit.write_text_atomic(tray.quit_marker(self.project), '')
        wait_for('the end of the tray', lambda: not self.tray_running(), 60)
        text = kit.read_text(os.path.join(self.state, 'tray.log'))
        expect('ended by itself', text.strip().splitlines()[-1].endswith('its main loop ended (quit, or SIGTERM).'))
        if 'Traceback' in text or 'Error' in text:
            raise AssertionError('Errors in tray.log:\n' + text)

    def check_tray_at_login(self):
        """What launchd does at the next login: it loads the job file."""
        try:
            launchd.load(self.tray_label)
            self.wait_for_tray(2)
            self.quit_tray()
        finally:
            removed = launchd.remove_job(self.tray_label)
            wait_for('the end of the tray', lambda: not self.tray_running())
        expect('login job removed', removed)
        expect('job loaded', launchd.is_loaded(self.tray_label), False)

    def check_menu(self):
        """The icon in this process: its menu opens, and a click on a line reaches the tray."""
        icon = tray_icon_macos.open_icon(self.project)
        send = icon.cocoa.send
        problems, clicks = [], []

        def view(color, count):
            document = {'color': color, 'attention': count, 'project': 'check', 'tooltip': ['check', 'line two']}
            result = tray.tray_view(document, self.project)

            def entry(text, kind, **more):
                return dict({'text': text, 'enabled': True, 'separator': False, 'icon': '', 'tooltip': text, 'kind': kind,
                             'target': '', 'quit': False, 'children': []}, **more)
            result['menu'] = [entry('Project', 'submenu', children=[entry('Inside é', 'inside')]),
                              entry('First {}'.format(count), 'first', icon=sorted(result['dots'])[0]),
                              entry('', 'separator', separator=True, enabled=False), entry('Quit', 'quit', quit=True)]
            return result

        class Handler:
            def start(self):
                icon.update(view('blue', 3))
                threading.Thread(target=script, daemon=True).start()

            def tick(self):
                pass

            def click(self, entry):
                clicks.append(entry['kind'])

        def in_loop(function):
            """Runs it in the icon's loop, and waits for it."""
            done = threading.Event()

            def work():
                try:
                    function()
                except Exception:
                    problems.append(traceback.format_exc())
                done.set()
            icon.post(work)
            if not done.wait(WAIT_SECONDS):
                raise AssertionError('The loop of the icon does not answer.')

        def titles():
            menu = send(icon.item, 'menu')
            count = send(menu, 'numberOfItems', result=ctypes.c_long)
            return [icon.cocoa.read(send(send(menu, 'itemAtIndex:', ctypes.c_long(index)), 'title')) for index in range(count)]

        def click_line(index):
            send(send(icon.item, 'menu'), 'performActionForItemAtIndex:', ctypes.c_long(index), result=None)

        def place():
            """(left, width) of the icon on the screen."""
            found = []

            def read():
                window = send(send(icon.item, 'button'), 'window')
                frame = send(window, 'valueForKey:', icon.cocoa.text('frame'))
                found.extend(float(part) for part in re.findall(r'-?[0-9.]+', icon.cocoa.read(send(frame, 'description'))))
            in_loop(read)
            return found[0], found[2]

        def script():
            try:
                in_loop(lambda: expect('menu', titles(), ['Project', 'First 3', '', 'Quit']))
                in_loop(lambda: click_line(1))
                in_loop(lambda: click_line(3))
                # macOS places a new icon a moment after it exists. Its menu opens under that place.
                wait_for('the icon in the menu bar', lambda: place()[0] > 0)
                time.sleep(1)
                left, width = place()
                click_mouse(left + width / 2, 12.0)
                wait_for('the menu opened by a click', lambda: icon.menu_open)
                time.sleep(1)
                self.picture('menu-open')
                in_loop(lambda: icon.update(view('red', 12)))
                in_loop(lambda: expect('open menu', titles()[1], 'First 3'))
                in_loop(lambda: send(send(icon.item, 'menu'), 'cancelTracking', result=None))
                wait_for('the closed menu', lambda: not icon.menu_open)
                in_loop(lambda: expect('menu after it closed', titles()[1], 'First 12'))
                self.picture('menu-closed')
            except BaseException:
                problems.append(traceback.format_exc())
            icon.post(icon.quit)

        icon.run(Handler(), 1)
        if problems:
            raise AssertionError('\n'.join(problems))
        expect('clicks', clicks, ['first', 'quit'])

    def check_settings_window(self):
        """The window opens, answers and closes, in each theme."""
        lock_path = dashboard.instance_paths(self.project)[0]

        def is_open():
            lock = dashboard.take_lock(lock_path)
            if lock is not None:
                lock.close()
            return lock is None

        for theme in ('light', 'dark'):
            window = subprocess.Popen(kit.script_command('dashboard', '--project-dir', self.project, '--theme', theme),
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            try:
                wait_for('the settings window', is_open)
                # Its lock comes first: another Python may still have to take over and draw it.
                wait_for('the settings window in front', lambda: front_pid() == str(window.pid))
                time.sleep(5)  # it reads the settings
                expect('the application in front', front_pid(), str(window.pid))
                self.picture('settings-' + theme)
                expect('ended early', window.poll(), None)
                dashboard.quit_running(self.project)
                output = window.communicate(timeout=WAIT_SECONDS)[0].decode('utf-8', 'replace')
                expect('exit code and output', (window.returncode, output), (0, ''))
            finally:
                if window.poll() is None:
                    window.kill()
                    window.wait()

    def check_terminal(self):
        """The command of a menu line runs in a terminal window, with the profile."""
        mark = os.path.join(self.project, "it's done")
        command = tray.terminal_command('/bin/sh', ['-c', 'printf %s "$PWD $CLAUDE_CONFIG_DIR" > "$0"', mark],
                                        self.project, '/tmp/my profile')
        expect('open', kit.run(command).code, 0)
        wait_for('the file written from the terminal', lambda: bool(kit.read_text(mark)))
        expect('folder and profile', kit.read_text(mark), '{} /tmp/my profile'.format(self.project))

    def check_notification(self):
        notify.notify('tgma', 'A notification of tools/macos_check.py')

    def check_keep_awake(self):
        def held():
            return 'caffeinate' in kit.run(['pmset', '-g', 'assertions']).out
        before = held()
        runner_quota_sleep.set_keep_awake(True)
        try:
            wait_for('caffeinate', held)
        finally:
            runner_quota_sleep.set_keep_awake(False)
        if not before:
            wait_for('the end of caffeinate', lambda: not held())

    def clean(self):
        for label in (self.tray_label, self.runner_label):
            launchd.remove_job(label)
        project_registry.remove_tgma_project(self.project)


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Checks the macOS parts of the kit on this Mac.')
    parser.add_argument('--pictures', help='folder of the screenshots')
    options = parser.parse_args(argv)
    if not kit.on_mac():
        print('This check needs a Mac.', file=sys.stderr)
        return 2
    if options.pictures:
        os.makedirs(options.pictures, exist_ok=True)
    root = os.path.realpath(tempfile.mkdtemp(prefix='tgma-check-'))
    # A folder name with a space: the job names and the commands must take it.
    project = os.path.join(root, 'tgma check {}'.format(os.getpid()))
    kit.write_text_atomic(os.path.join(project, '.tgma', 'config.json'), '{}\n')
    kit.run(['git', 'init', '--quiet', project])
    print('Python {} ({})'.format(sys.version.split()[0], sys.executable))
    check = Check(project, options.pictures)
    failed = 0
    try:
        for name in ('runner_schedule', 'runner_removed', 'tray_start', 'tray_at_login', 'menu', 'settings_window',
                     'terminal', 'notification', 'keep_awake'):
            started = time.monotonic()
            try:
                getattr(check, 'check_' + name)()
                print('PASS {} ({:.1f}s)'.format(name, time.monotonic() - started), flush=True)
            except Exception:
                failed += 1
                print('FAIL {}\n{}'.format(name, traceback.format_exc()), flush=True)
                check.picture('failed-' + name)
                print('    in front: ' + kit.run(['lsappinfo', 'info', kit.run(['lsappinfo', 'front']).out.strip()]).out)
        if failed:
            for name in ('runner-start.log', 'tray.log'):
                print('--- {}\n{}'.format(name, kit.read_text(os.path.join(check.state, name)) or ''))
    finally:
        check.clean()
        shutil.rmtree(root, ignore_errors=True)
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
