"""Prints the key of an API backend: the apiKeyHelper of its Claude Code sessions.

The child process of an API backend never gets the key in its environment, so the
agent's commands do not see it there. Claude Code runs this script to get it
(docs/backends.md#the-key-and-the-agent). The runner imports it to check that a key
exists, from the same sources:
1. ~/.tgma/secrets.json, { "<KeyName>": "<key>" };
2. the variable as the service sees it: the systemd user manager on Linux, launchd on macOS
   (launchctl setenv), the user (then machine) environment on Windows.
Not the process environment: the runner's own variables do not reach this script.

  --key-name  The backend's keyEnv, for example OPENROUTER_API_KEY. Without it, nothing is
              printed (the module is only imported for its functions).
"""
import kit

import argparse
import os
import re
import sys


def is_windows():
    return os.name == 'nt'


def read_windows_variable(name, scope):
    """The variable of the Windows 'User' or 'Machine' environment as the registry holds
    it, or '' (what [Environment]::GetEnvironmentVariable(name, scope) returned)."""
    import winreg
    if scope == 'User':
        root, path = winreg.HKEY_CURRENT_USER, 'Environment'
    else:
        root, path = winreg.HKEY_LOCAL_MACHINE, r'System\CurrentControlSet\Control\Session Manager\Environment'
    try:
        with winreg.OpenKey(root, path) as key:
            value, kind = winreg.QueryValueEx(key, name)
    except OSError:
        return ''
    if kind == winreg.REG_EXPAND_SZ:
        value = winreg.ExpandEnvironmentStrings(value)
    return value if isinstance(value, str) else ''


# The variable as the runner service gets it, without reading the process environment.
def read_persistent_variable(name):
    if is_windows():
        for scope in ('User', 'Machine'):
            value = read_windows_variable(name, scope)
            if value:
                return value
        return ''
    if kit.on_mac():
        done = kit.run(['launchctl', 'getenv', name])
        return done.out.rstrip('\n') if done.code == 0 else ''
    # Without systemctl the command is not found and prints nothing.
    prefix = '{}='.format(name)
    for line in kit.run(['systemctl', '--user', 'show-environment']).lines:
        if line.startswith(prefix):
            return line[len(prefix):]
    return ''


def read_backend_key(name):
    if not re.search(r'^[A-Za-z_][A-Za-z0-9_]*$', name or ''):
        return ''
    user_home = os.environ.get('USERPROFILE') if is_windows() else os.environ.get('HOME')
    if user_home:
        file = os.path.join(kit.user_folder(user_home), 'secrets.json')
        if os.path.exists(file):
            secrets = kit.read_json(file)
            if isinstance(secrets, dict):
                for key, value in secrets.items():
                    # PowerShell reads a property whatever its case.
                    if key.lower() == name.lower():
                        if value:
                            return value if isinstance(value, str) else str(value)
                        break
    return str(read_persistent_variable(name))


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Prints the key of an API backend.')
    parser.add_argument('--key-name', default='')
    options = parser.parse_args(argv)
    if options.key_name:
        key = read_backend_key(options.key_name)
        if not key:
            print('No key for {} in ~/.tgma/secrets.json or the service environment.'.format(options.key_name),
                  file=sys.stderr)
            return 1
        sys.stdout.write(key)
    return 0


if __name__ == '__main__':
    sys.exit(main())
