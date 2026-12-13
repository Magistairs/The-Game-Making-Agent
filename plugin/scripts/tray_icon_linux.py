"""The Linux backend of the tgma tray icon: draws what tray.py decides.

A StatusNotifierItem (the tray protocol of KDE, and of GNOME with the AppIndicator
extension) with a com.canonical.dbusmenu menu and desktop notifications, over D-Bus with
Gio. PyGObject (python3-gi, installed by default on Ubuntu) is the one module outside the
standard library, and it is imported when the icon starts, never when this file is loaded.

tray.py hands this backend plain data (a view: pixels, hover lines, menu entries) and gets
the clicks back. Nothing here reads the project or decides what a click does.

One tray per project: the icon owns a D-Bus name made from the project folder. When the
tray host (the StatusNotifierWatcher) is not up yet, as at login when the tray starts before
the shell's AppIndicator extension, the icon waits for it for HOST_WAIT_SECONDS
(TGMA_TRAY_HOST_WAIT overrides it) before giving up.
"""
import kit

import hashlib
import os
import shutil
import signal
import subprocess
import sys
import time
import warnings

HOST_WAIT_SECONDS = 180  # how long to wait for the tray host at start (login)
MENU_OPEN_MAX_SECONDS = 120  # a menu without a "closed" event counts as closed after this
CLOSE_SYNC_DELAY_MS = 500  # held menu changes wait this long after "closed"
CONFIRM_TIMEOUT_SECONDS = 600  # a question box left open is closed after this
# GNOME ubuntu-appindicators renders icon-data on the right; prefix a colored dot so status shows on the left.
ICON_PREFIX = {
    'green': '\U0001F7E2 ',
    'red': '\U0001F534 ',
    'gray': '⚪ ',
}
WATCHER = 'org.kde.StatusNotifierWatcher'
ITEM_PATH = '/StatusNotifierItem'
MENU_PATH = '/MenuBar'
NO_HOST = ('No tray host ({}) on this desktop. On GNOME, enable the AppIndicator extension '
           '(ubuntu-appindicators on Ubuntu, or "AppIndicator and KStatusNotifierItem Support").'.format(WATCHER))
EMPTY_VIEW = {'id': 'tgma', 'title': 'tgma', 'color': 'gray', 'badge': '', 'pixmaps': [], 'tooltip': ['tgma'], 'menu': []}


class TrayUnavailable(Exception):
    """This desktop cannot show the icon: the message says why."""


# ---------------------------------------------------------------- menu (no D-Bus here)

def menu_entries(menu, revision):
    """The menu as (id, properties, entry) tuples: the entries of menu_tree, then those of
    its submenus."""
    tree = menu_tree(menu, revision)
    return [row[:3] for row in tree] + [child for row in tree for child in row[3]]


def menu_tree(menu, revision):
    """The menu as (id, properties, entry, children) tuples, from the entries of
    tray.menu_model: the data entries, then its last two, Quit and the line above it, which
    keep the ids 998 and 999 of their revision. The children, (id, properties, entry) tuples,
    take the ids after the data entries. Each revision gets ids of its own. The GNOME
    AppIndicator extension keeps an item it already knows by its id, with its old type and
    properties: a reused id would show a stale label (a separator, or "Quit" on a line that
    opens the repository)."""
    base = revision * 1000
    closing = menu[-2:] if len(menu) >= 2 and menu[-1].get('quit') else []
    data = menu[:len(menu) - len(closing)][:997]
    tree = []
    next_id = base + len(data) + 1
    for index, entry in enumerate(data):
        children = []
        for child in entry.get('children') or []:
            children.append((next_id, entry_properties(child), child))
            next_id += 1
        tree.append((base + index + 1, entry_properties(entry), entry, children))
    for entry in closing:
        tree.append((base + (999 if entry.get('quit') else 998), entry_properties(entry), entry, []))
    return tree


def entry_properties(entry):
    """The dbusmenu properties of one entry."""
    if entry.get('separator'):
        return {'type': 'separator'}
    label = (entry.get('text') or '').replace('_', '__')  # _ marks a mnemonic
    prefix = ICON_PREFIX.get(entry.get('icon') or '', '')
    properties = {'label': prefix + label, 'enabled': bool(entry.get('enabled'))}
    if entry.get('children'):
        properties['children-display'] = 'submenu'
    return properties


def menu_structure(menu):
    """What fixes the ids of a menu: per entry its type and what a click does, never its text
    or enabled state. A change here needs a new revision with new ids; any other change is
    sent as ItemsPropertiesUpdated."""
    return [(bool(entry.get('separator')), entry.get('kind'), entry.get('target'),
             menu_structure(entry.get('children') or [])) for entry in menu]


def host_wait_seconds():
    try:
        return max(1, int(kit.getenv('TRAY_HOST_WAIT', HOST_WAIT_SECONDS)))
    except ValueError:
        return HOST_WAIT_SECONDS


def bus_names_for(project_dir):
    """The bus name of the project's tray under the kit's name, then under its old one (a
    tray started before the rename still holds that one)."""
    digest = hashlib.sha256(os.path.realpath(project_dir).encode('utf-8')).hexdigest()[:16]
    return ['org.kde.StatusNotifierItem-{}-h{}'.format(name, digest) for name in kit.names()]


def bus_name_for(project_dir):
    return bus_names_for(project_dir)[0]


def question_command(question):
    """The command of the dialog tool that asks a yes/no question (exit code 0 is yes), or
    None when none is installed."""
    if shutil.which('zenity'):
        return ['zenity', '--question', '--title=tgma', '--text=' + question]
    if shutil.which('kdialog'):
        return ['kdialog', '--title', 'tgma', '--yesno', question]
    return None


# ---------------------------------------------------------------- D-Bus

ITEM_XML = """
<node>
  <interface name="org.kde.StatusNotifierItem">
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="WindowId" type="i" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="IconPixmap" type="a(iiay)" access="read"/>
    <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="Menu" type="o" access="read"/>
    <method name="ContextMenu"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
    <method name="Activate"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
    <method name="SecondaryActivate"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
    <method name="Scroll"><arg name="delta" type="i" direction="in"/><arg name="orientation" type="s" direction="in"/></method>
    <signal name="NewTitle"/>
    <signal name="NewIcon"/>
    <signal name="NewToolTip"/>
    <signal name="NewStatus"><arg name="status" type="s"/></signal>
  </interface>
</node>
"""

MENU_XML = """
<node>
  <interface name="com.canonical.dbusmenu">
    <property name="Version" type="u" access="read"/>
    <property name="TextDirection" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconThemePath" type="as" access="read"/>
    <method name="GetLayout">
      <arg type="i" name="parentId" direction="in"/>
      <arg type="i" name="recursionDepth" direction="in"/>
      <arg type="as" name="propertyNames" direction="in"/>
      <arg type="u" name="revision" direction="out"/>
      <arg type="(ia{sv}av)" name="layout" direction="out"/>
    </method>
    <method name="GetGroupProperties">
      <arg type="ai" name="ids" direction="in"/>
      <arg type="as" name="propertyNames" direction="in"/>
      <arg type="a(ia{sv})" name="properties" direction="out"/>
    </method>
    <method name="GetProperty">
      <arg type="i" name="id" direction="in"/>
      <arg type="s" name="name" direction="in"/>
      <arg type="v" name="value" direction="out"/>
    </method>
    <method name="Event">
      <arg type="i" name="id" direction="in"/>
      <arg type="s" name="eventId" direction="in"/>
      <arg type="v" name="data" direction="in"/>
      <arg type="u" name="timestamp" direction="in"/>
    </method>
    <method name="EventGroup">
      <arg type="a(isvu)" name="events" direction="in"/>
      <arg type="ai" name="idErrors" direction="out"/>
    </method>
    <method name="AboutToShow">
      <arg type="i" name="id" direction="in"/>
      <arg type="b" name="needUpdate" direction="out"/>
    </method>
    <method name="AboutToShowGroup">
      <arg type="ai" name="ids" direction="in"/>
      <arg type="ai" name="updatesNeeded" direction="out"/>
      <arg type="ai" name="idErrors" direction="out"/>
    </method>
    <signal name="ItemsPropertiesUpdated">
      <arg type="a(ia{sv})" name="updatedProps"/>
      <arg type="a(ias)" name="removedProps"/>
    </signal>
    <signal name="LayoutUpdated">
      <arg type="u" name="revision"/>
      <arg type="i" name="parent"/>
    </signal>
    <signal name="ItemActivationRequested">
      <arg type="i" name="id"/>
      <arg type="u" name="timestamp"/>
    </signal>
  </interface>
</node>
"""


def load_gio():
    """Gio and GLib, imported only now: the rest of this file needs neither."""
    try:
        from gi.repository import Gio, GLib
    except (ImportError, ValueError) as error:
        raise TrayUnavailable('The tray icon needs PyGObject (the package python3-gi on Debian and Ubuntu): '
                              '{}'.format(error))
    return Gio, GLib


def session_bus():
    Gio, _GLib = load_gio()
    try:
        return Gio.bus_get_sync(Gio.BusType.SESSION, None)
    except Exception as error:
        raise TrayUnavailable('No D-Bus session bus ({}): the tray needs a desktop session.'.format(error))


def own_name(bus, name):
    """True if this process now owns name; False if another tray holds it."""
    Gio, GLib = load_gio()
    reply = bus.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
                          'RequestName', GLib.Variant('(su)', (name, 4)),  # 4: DO_NOT_QUEUE
                          GLib.VariantType('(u)'), Gio.DBusCallFlags.NONE, -1, None)
    return reply.unpack()[0] in (1, 4)  # PRIMARY_OWNER or ALREADY_OWNER


def has_owner(bus, name):
    Gio, GLib = load_gio()
    reply = bus.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
                          'NameHasOwner', GLib.Variant('(s)', (name,)), GLib.VariantType('(b)'),
                          Gio.DBusCallFlags.NONE, -1, None)
    return reply.unpack()[0]


def wait_for_owner(bus, name, seconds):
    """Waits until name has an owner on bus, for at most seconds. True if it has one."""
    Gio, GLib = load_gio()
    if has_owner(bus, name):
        return True
    loop = GLib.MainLoop()
    found = []

    def appeared(*_args):
        found.append(True)
        loop.quit()

    watch = Gio.bus_watch_name_on_connection(bus, name, Gio.BusNameWatcherFlags.NONE, appeared, None)
    GLib.timeout_add_seconds(max(1, int(seconds)), loop.quit)
    loop.run()
    Gio.bus_unwatch_name(watch)
    return bool(found)


def check(project_dir):
    """(code, message): 0 when the tray of this project runs, 3 when it does not, 2 when
    this desktop has no tray host. Raises TrayUnavailable without a session bus or Gio."""
    bus = session_bus()
    if not has_owner(bus, WATCHER):
        return 2, NO_HOST
    if any(has_owner(bus, name) for name in bus_names_for(project_dir)):
        return 0, 'The tray is already running.'
    return 3, ''


def open_icon(project_dir, on_wait=None, say=print):
    """The icon of a project, ready to run, or None when this project already has its tray.
    Raises TrayUnavailable when this desktop cannot show it. 'on_wait' is called before a
    wait for the tray host, and 'say' gets the lines about that wait."""
    bus = session_bus()
    if not has_owner(bus, WATCHER):
        # At login the tray can start before the shell's tray host: wait for it.
        if on_wait is not None:
            on_wait()
        seconds = host_wait_seconds()
        say('No tray host yet: waiting {} s for it.'.format(seconds))
        if not wait_for_owner(bus, WATCHER, seconds):
            raise TrayUnavailable(NO_HOST)
        say('Tray host found.')
    name = bus_name_for(project_dir)
    if any(has_owner(bus, old) for old in bus_names_for(project_dir)[1:]) or not own_name(bus, name):
        return None
    return Icon(bus, name)


class Icon:
    """The icon and its menu (see menu_entries for the ids)."""

    def __init__(self, bus, bus_name):
        self.Gio, self.GLib = load_gio()
        self.bus = bus
        self.bus_name = bus_name
        self.handler = None  # the tray.TrayController, once run() has it
        self.view = dict(EMPTY_VIEW)
        self.revision = 1
        self.shown = []  # the entries the menu shows (see sync_menu), not always view['menu']
        self.menu_opened_at = None  # monotonic time of the last open, None when closed
        self.loop = self.GLib.MainLoop()

    # ------------------------------------------------ what tray.py calls

    def update(self, view):
        """Shows a new view: only what changed goes out on the bus."""
        old = self.view
        self.view = view
        if (old.get('color'), old.get('badge')) != (view.get('color'), view.get('badge')):
            self.emit(ITEM_PATH, 'org.kde.StatusNotifierItem', 'NewIcon')
        if old.get('tooltip') != view.get('tooltip'):
            self.emit(ITEM_PATH, 'org.kde.StatusNotifierItem', 'NewToolTip')
        if old.get('title') != view.get('title'):
            self.emit(ITEM_PATH, 'org.kde.StatusNotifierItem', 'NewTitle')
        self.sync_menu()

    def post(self, function):
        """Runs a function in the icon's loop. Safe from any thread."""
        self.GLib.idle_add(lambda: (function(), False)[1])

    def notify(self, summary, body, urgent):
        V = self.GLib.Variant
        hints = {'urgency': V('y', 2 if urgent else 1)}
        params = V('(susssasa{sv}i)', ('tgma', 0, '', summary, body, [], hints, -1))
        self.bus.call('org.freedesktop.Notifications', '/org/freedesktop/Notifications',
                      'org.freedesktop.Notifications', 'Notify', params, None,
                      self.Gio.DBusCallFlags.NONE, -1, None, None, None)

    def confirm(self, question, warning=False):
        """Asks a yes/no question with zenity or kdialog and waits for the answer: call it
        from a thread other than the loop's. None when no dialog tool is installed."""
        command = question_command(question)
        if command is None:
            return None
        try:
            return kit.run(command, timeout=CONFIRM_TIMEOUT_SECONDS).code == 0
        except (OSError, subprocess.TimeoutExpired) as error:
            print('Could not ask: {}'.format(error), file=sys.stderr)
            return False

    def notice(self, text):
        """A message about a click that did not work."""
        self.notify('tgma', text, False)

    def quit(self):
        self.loop.quit()

    def run(self, handler, poll_seconds):
        """Shows the icon and serves it until quit() or SIGTERM. 'handler' gets start(), then
        tick() every poll_seconds, activate() for a click on the icon and click(entry) for a
        click on a menu entry."""
        Gio, GLib = self.Gio, self.GLib
        self.handler = handler
        item_info = Gio.DBusNodeInfo.new_for_xml(ITEM_XML).interfaces[0]
        menu_info = Gio.DBusNodeInfo.new_for_xml(MENU_XML).interfaces[0]
        with warnings.catch_warnings():
            # Newer PyGObject deprecates register_object and GLib.unix_signal_add, but older
            # ones lack their replacements.
            warnings.simplefilter('ignore')
            self.bus.register_object(ITEM_PATH, item_info, self.on_item_call, self.on_item_property, None)
            self.bus.register_object(MENU_PATH, menu_info, self.on_menu_call, self.on_menu_property, None)
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, self.loop.quit)
        # Registers now, and again if the shell restarts.
        Gio.bus_watch_name_on_connection(self.bus, WATCHER, Gio.BusNameWatcherFlags.NONE,
                                         self.register_with_watcher, None)
        handler.start()
        GLib.timeout_add_seconds(poll_seconds, lambda: (handler.tick(), True)[1])
        self.loop.run()

    # ------------------------------------------------ menu

    def menu_items(self):
        return [(i, props) for i, props, _entry in menu_entries(self.shown, self.revision)]

    def menu_is_open(self):
        return self.menu_opened_at is not None and time.monotonic() - self.menu_opened_at < MENU_OPEN_MAX_SECONDS

    def menu_event(self, event_id, item_id=0):
        # A submenu that closes leaves the menu open.
        if event_id == 'closed' and any(i == item_id and children
                                        for i, _p, _e, children in menu_tree(self.shown, self.revision)):
            return
        if event_id == 'opened':
            self.menu_opened_at = time.monotonic()
        elif event_id == 'closed':
            self.menu_opened_at = None
            # A host may send "clicked" after "closed": the ids must still match it then.
            self.GLib.timeout_add(CLOSE_SYNC_DELAY_MS, lambda: (self.sync_menu(), False)[1])

    def sync_menu(self):
        """Brings the menu to view['menu']. A new structure gets a new revision and new ids
        (LayoutUpdated), held while the menu is open: the shell rebuilds the whole menu then.
        Other changes keep the ids and go out as ItemsPropertiesUpdated."""
        menu = self.view.get('menu') or []
        if menu == self.shown:
            return
        if menu_structure(menu) != menu_structure(self.shown):
            if self.menu_is_open():
                return
            self.shown = menu
            self.revision += 1
            self.emit(MENU_PATH, 'com.canonical.dbusmenu', 'LayoutUpdated',
                      self.GLib.Variant('(ui)', (self.revision, 0)))
            return
        old = menu_entries(self.shown, self.revision)
        self.shown = menu
        updated = [(i, self.variant_props(props)) for (i, props, _), (_, before, _) in
                   zip(menu_entries(menu, self.revision), old) if props != before]
        if updated:
            self.emit(MENU_PATH, 'com.canonical.dbusmenu', 'ItemsPropertiesUpdated',
                      self.GLib.Variant('(a(ia{sv})a(ias))', (updated, [])))

    def variant_props(self, props, names=None):
        V = self.GLib.Variant
        out = {}
        for key, value in props.items():
            if names and key not in names:
                continue
            if isinstance(value, bool):
                out[key] = V('b', value)
            else:
                out[key] = V('s', value)
        return out

    def layout(self, names, parent=0):
        """The layout under the item 'parent', 0 being the whole menu."""
        V = self.GLib.Variant

        def node(item_id, props, children):
            return (item_id, self.variant_props(props, names),
                    [V('(ia{sv}av)', node(i, p, [])) for i, p, _entry in children])

        tree = menu_tree(self.shown, self.revision)
        for item_id, props, _entry, children in tree:
            if item_id == parent:
                return node(item_id, props, children)
        return (0, {'children-display': V('s', 'submenu')},
                [V('(ia{sv}av)', node(i, p, children)) for i, p, _entry, children in tree])

    def on_menu_call(self, conn, sender, path, iface, method, params, invocation):
        V = self.GLib.Variant
        args = params.unpack()
        if method == 'GetLayout':
            invocation.return_value(V('(u(ia{sv}av))', (self.revision, self.layout(args[2], args[0]))))
        elif method == 'GetGroupProperties':
            ids, names = args
            items = dict(self.menu_items())
            if not ids:
                ids = list(items)
            result = [(i, self.variant_props(items[i], names)) for i in ids if i in items]
            invocation.return_value(V('(a(ia{sv}))', (result,)))
        elif method == 'GetProperty':
            props = self.variant_props(dict(self.menu_items()).get(args[0], {}))
            if args[1] in props:
                invocation.return_value(V('(v)', (props[args[1]],)))
            else:
                invocation.return_dbus_error('com.canonical.dbusmenu.UnknownProperty', args[1])
        elif method == 'Event':
            invocation.return_value(None)
            self.menu_event(args[1], args[0])
            if args[1] == 'clicked':
                self.on_click(args[0])
        elif method == 'EventGroup':
            for item_id, event_id, _data, _time in args[0]:
                self.menu_event(event_id, item_id)
                if event_id == 'clicked':
                    self.on_click(item_id)
            invocation.return_value(V('(ai)', ([],)))
        elif method == 'AboutToShow':
            self.menu_event('opened')
            invocation.return_value(V('(b)', (False,)))
        elif method == 'AboutToShowGroup':
            self.menu_event('opened')
            invocation.return_value(V('(aiai)', ([], [])))

    def on_menu_property(self, conn, sender, path, iface, name):
        V = self.GLib.Variant
        return {'Version': V('u', 3), 'TextDirection': V('s', 'ltr'),
                'Status': V('s', 'normal'), 'IconThemePath': V('as', [])}.get(name)

    def on_click(self, item_id):
        # An id of an older revision matches nothing, so a stale menu line does nothing.
        found = [entry for i, _props, entry in menu_entries(self.shown, self.revision) if i == item_id]
        if found and self.handler is not None:
            self.handler.click(found[0])

    # ------------------------------------------------ item

    def on_item_call(self, conn, sender, path, iface, method, params, invocation):
        invocation.return_value(None)
        if method in ('Activate', 'SecondaryActivate') and self.handler is not None:
            self.handler.activate()  # a left or middle click

    def on_item_property(self, conn, sender, path, iface, name):
        V = self.GLib.Variant
        view = self.view
        tooltip = view.get('tooltip') or ['tgma']
        values = {
            'Category': V('s', 'ApplicationStatus'),
            'Id': V('s', view.get('id') or 'tgma'),
            'Title': V('s', view.get('title') or 'tgma'),
            'Status': V('s', 'Active'),
            'WindowId': V('i', 0),
            'IconName': V('s', ''),
            'IconPixmap': V('a(iiay)', view.get('pixmaps') or []),
            'ToolTip': V('(sa(iiay)ss)', ('', [], tooltip[0], '\n'.join(tooltip[1:]))),
            'ItemIsMenu': V('b', False),  # False: a left click calls Activate (the dashboard)
            'Menu': V('o', MENU_PATH),
        }
        return values.get(name)

    def emit(self, path, iface, name, params=None):
        try:
            self.bus.emit_signal(None, path, iface, name, params)
        except Exception as error:  # a vanished bus must not stop the refresh
            print('Could not emit {}: {}'.format(name, error), file=sys.stderr)

    def register_with_watcher(self, *_args):
        V = self.GLib.Variant
        try:
            self.bus.call_sync(WATCHER, '/StatusNotifierWatcher', WATCHER, 'RegisterStatusNotifierItem',
                               V('(s)', (self.bus_name,)), None, self.Gio.DBusCallFlags.NONE, -1, None)
        except Exception as error:
            print('Could not register with {}: {}'.format(WATCHER, error), file=sys.stderr)
