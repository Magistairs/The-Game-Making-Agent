"""Reports whether a browser profile or a password store sits in the same OS user as the
runner. Read-only, and it prints names only, never a file name inside them or any content.

The runner's unattended `claude -p` sessions run as the user who started it, and an
allowlist is not a sandbox (docs/runner.md). Run this on the machine where the runner
runs. Exit code 0: nothing found. Exit code 3: something found. See config/isolation.md.

--home-dir: the home folder to inspect. Default: the user's home folder.
"""
import kit

import argparse
import os
import sys

# Folders under the home folder, with what each one is. Windows, Linux and macOS locations.
CANDIDATES = [
    ('AppData/Local/Google/Chrome/User Data', 'Chrome profile'),
    ('AppData/Local/Microsoft/Edge/User Data', 'Edge profile'),
    ('AppData/Local/BraveSoftware/Brave-Browser/User Data', 'Brave profile'),
    ('AppData/Roaming/Mozilla/Firefox/Profiles', 'Firefox profile'),
    ('.config/google-chrome', 'Chrome profile'),
    ('.config/chromium', 'Chromium profile'),
    ('.config/microsoft-edge', 'Edge profile'),
    ('.config/BraveSoftware/Brave-Browser', 'Brave profile'),
    ('.mozilla/firefox', 'Firefox profile'),
    ('snap/firefox/common/.mozilla/firefox', 'Firefox profile'),
    ('snap/chromium/common/chromium', 'Chromium profile'),
    ('Library/Application Support/Google/Chrome', 'Chrome profile'),
    ('Library/Application Support/Firefox/Profiles', 'Firefox profile'),
    ('Library/Keychains', 'macOS keychain'),
    ('.local/share/keyrings', 'GNOME keyring'),
    ('.local/share/kwalletd', 'KDE wallet'),
    ('.password-store', 'pass password store'),
    ('.gnupg', 'GnuPG keys'),
    ('AppData/Roaming/Bitwarden', 'Bitwarden data'),
    ('.config/Bitwarden', 'Bitwarden data'),
    ('AppData/Roaming/KeePass', 'KeePass data'),
    ('.config/keepassxc', 'KeePassXC data'),
    ('.config/1Password', '1Password data'),
    ('.aws', 'cloud credentials (AWS)'),
]
# Not listed on purpose: the `gh` and `claude` logins and SSH keys, which the runner needs.


def find_stores(home_dir):
    """The names of what was found under 'home_dir', sorted without regard to case, each
    one once."""
    found = []
    for folder, name in CANDIDATES:
        if os.path.isdir(os.path.join(home_dir, *folder.split('/'))):
            found.append(name)
    # KeePass databases, by extension, in the usual folders only (their names are never printed).
    for folder in ('Documents', 'Desktop', 'Downloads'):
        path = os.path.join(home_dir, folder)
        if os.path.isdir(path):
            try:
                names = os.listdir(path)
            except OSError:
                names = []
            if any(name.lower().endswith('.kdbx') and os.path.isfile(os.path.join(path, name)) for name in names):
                found.append('KeePass database (in {})'.format(folder))
    unique = {}
    for name in sorted(found, key=lambda text: text.lower()):
        unique.setdefault(name.lower(), name)
    return list(unique.values())


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--home-dir', default='')
    arguments = parser.parse_args(argv)
    home_dir = arguments.home_dir or os.path.expanduser('~')
    if not home_dir or home_dir == '~':
        home_dir = os.environ.get('HOME', '')

    found = find_stores(home_dir)
    if not found:
        print('Nothing found: no known browser profile or password store in this OS user.')
        return 0
    print('Found in the same OS user as the runner (an unattended session could reach it):')
    for name in found:
        print('- ' + name)
    print('See config/isolation.md in the plugin: a separate OS user or a VM keeps these out of reach.')
    return 3


if __name__ == '__main__':
    sys.exit(main())
