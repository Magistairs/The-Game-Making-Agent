"""Shows a desktop notification: a Windows toast (WinRT, through Windows PowerShell 5.1,
no extra module), on Linux a freedesktop notification (notify-send, else gdbus), or on macOS
a notification of the system (osascript).

On Windows the toast stays in the notification center and is listed under Windows
PowerShell. On Linux the notification goes to the session bus of the logged-in user, also
from a systemd user service. On macOS it is listed under Script Editor. It fails if it cannot be shown, such as when Windows
notifications are turned off or no Linux notification server answers.

--title       First line of the notification.
--message     Text under the title.
--no-show     Show nothing: print the XML of the toast on Windows, or the command line on
              Linux and macOS, one argument per line.
--linux-tool  Linux only: auto (default), notify-send or gdbus. For tests.
"""
import kit

import argparse
import base64
import os
import re
import shutil
import sys
from xml.sax.saxutils import escape

LINUX_TOOLS = ['auto', 'notify-send', 'gdbus']

# The application ID of Windows PowerShell: Windows drops the toasts of unknown ones.
APP_ID = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe'

# Shows the toast whose XML is in TGMA_TOAST_XML. WinRT is reached through Windows
# PowerShell, which every Windows has. Show does not fail when notifications are off, so
# the setting is printed first.
_TOAST_SCRIPT = '''$ErrorActionPreference = 'Stop'
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml($env:TGMA_TOAST_XML)
$notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:TGMA_TOAST_APP_ID)
$setting = [string]$notifier.Setting
if ($setting -and $setting -ne 'Enabled') { "Setting=$setting"; exit 3 }
$notifier.Show((New-Object Windows.UI.Notifications.ToastNotification $xml))
'''


def _windows():
    return os.name == 'nt'


def _find_command(name):
    return shutil.which(name)


def convert_to_gvariant_string(text):
    """A GVariant string literal, so that quotes in a title cannot change the call."""
    return "'" + text.replace('\\', '\\\\').replace("'", "\\'") + "'"


def _linux_command(texts, linux_tool):
    tool = linux_tool
    if tool == 'auto':
        tool = 'gdbus'
        if _find_command('notify-send'):
            tool = 'notify-send'
    if tool == 'notify-send':
        # -- ends the options: a title that starts with - stays text.
        return 'notify-send', ['--app-name=tgma', '--', texts[0], texts[1]]
    return 'gdbus', ['call', '--session', '--dest', 'org.freedesktop.Notifications',
                     '--object-path', '/org/freedesktop/Notifications',
                     '--method', 'org.freedesktop.Notifications.Notify',
                     "'tgma'", 'uint32 0', "''", convert_to_gvariant_string(texts[0]),
                     convert_to_gvariant_string(texts[1]), '@as []', '@a{sv} {}', 'int32 -1']


def mac_command(texts):
    """The texts are arguments, never part of the script."""
    return ['osascript', '-e', 'on run argv',
            '-e', 'display notification (item 2 of argv) with title (item 1 of argv)',
            '-e', 'end run', '--', texts[0], texts[1]]


def _session_bus():
    """A systemd user service may start without the session bus address."""
    if os.environ.get('DBUS_SESSION_BUS_ADDRESS'):
        return
    bus = '/run/user/{}/bus'.format(os.getuid())
    if os.path.exists(bus):
        os.environ['DBUS_SESSION_BUS_ADDRESS'] = 'unix:path=' + bus


def _toast_xml(texts):
    # Text nodes escape the rest.
    return ('<toast><visual><binding template="ToastGeneric"><text>{}</text><text>{}</text>'
            '</binding></visual></toast>').format(escape(texts[0]), escape(texts[1]))


def _show_toast(xml):
    encoded = base64.b64encode(_TOAST_SCRIPT.encode('utf-16-le')).decode('ascii')
    # Windows PowerShell 5.1 is part of Windows: this system call needs nothing installed.
    done = kit.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-OutputFormat', 'Text',
                    '-EncodedCommand', encoded],
                   env=dict(os.environ, TGMA_TOAST_XML=xml, TGMA_TOAST_APP_ID=APP_ID))
    for line in done.lines:
        if line.startswith('Setting='):
            raise kit.KitError('Windows does not show notifications ({}).'.format(line[8:].strip()))
    if done.code != 0:
        raise kit.KitError('The toast failed (exit code {}): {}'.format(
            done.code, (done.out + done.err).strip()))


def notify(title, message, no_show=False, linux_tool='auto'):
    """Shows the notification. With no_show, returns the text to print instead."""
    # Control characters are not allowed in XML, and break a notification's lines.
    texts = [re.sub(r'[\x00-\x1F]+', ' ', text) for text in (title, message)]

    if not _windows():
        if kit.on_mac():
            command, *arguments = mac_command(texts)
        else:
            command, arguments = _linux_command(texts, linux_tool)
        if no_show:
            return '\n'.join([command] + arguments)
        if not kit.on_mac() and not _find_command(command):
            raise kit.KitError('No {} command: install libnotify-bin (notify-send) or '
                               'libglib2.0-bin (gdbus).'.format(command))
        if not kit.on_mac():
            _session_bus()
        done = kit.run([command] + arguments)
        if done.code != 0:
            raise kit.KitError('{} failed (exit code {}): {}'.format(
                command, done.code, (done.out + done.err).strip()))
        return None

    xml = _toast_xml(texts)
    if no_show:
        return xml
    _show_toast(xml)
    return None


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--title', required=True)
    parser.add_argument('--message', required=True)
    parser.add_argument('--no-show', action='store_true')
    parser.add_argument('--linux-tool', choices=LINUX_TOOLS, default='auto')
    options = parser.parse_args(argv)
    try:
        text = notify(options.title, options.message, options.no_show, options.linux_tool)
    except kit.KitError as error:
        print(error, file=sys.stderr)
        return 1
    if text is not None:
        print(text)
    return 0


if __name__ == '__main__':
    sys.exit(main())
