"""Writes the backend choice of the onboarding workflow step into .tgma/config.json.

Choice: claude (default: removes nothing, adds nothing), openrouter, agy or both.
An option whose tool or key is missing (no agy on PATH, no OpenRouter key) never fails:
the backend is left out of the config and the output says what to install or set.
Prints one JSON line: { "added": [...], "missing": [ { "backend", "need" } ] }.
See docs/backends.md.

    python3 plugin/scripts/onboard_backends.py --choice both --config-path .tgma/config.json

--has-agy and --has-key (true or false) override the detection of `agy` on PATH and of the
OpenRouter key (tests).
"""
import kit
import backend_key

import argparse
import json
import os
import shutil
import sys

CHOICES = ('claude', 'openrouter', 'agy', 'both')

# Placeholders, config only: free models and agy models come and go (docs/backends.md).
OPEN_ROUTER_MODELS = {
    'opus': 'nvidia/nemotron-3-ultra-550b-a55b:free',
    'sonnet': 'nvidia/nemotron-3-ultra-550b-a55b:free',
    'haiku': 'google/gemma-4-31b-it:free',
}
AGY_MODELS = {'opus': 'gemini-4-carbon-high', 'sonnet': 'gemini-4-neon-medium', 'haiku': 'gemini-4-hydrogen-medium'}
KEY_NAME = 'OPENROUTER_API_KEY'


def _is_true(value):
    """Whether PowerShell reads the value as true: a table always is, a list of one item is
    what its item is."""
    if isinstance(value, list):
        return _is_true(value[0]) if len(value) == 1 else bool(value)
    return True if isinstance(value, dict) else bool(value)


def onboard_backends(choice='claude', config_path=None, has_agy=None, has_key=None):
    """Adds the chosen backends to the config and returns {'added', 'missing'}. A config
    that is not a JSON object is a kit.KitError."""
    want_open_router = choice in ('openrouter', 'both')
    want_agy = choice in ('agy', 'both')
    added = []
    missing = []

    if has_agy is None:
        has_agy = bool(shutil.which('agy'))
    if has_key is None:
        has_key = bool(backend_key.read_backend_key(KEY_NAME))

    config = {}
    if os.path.exists(config_path):
        try:
            config = json.loads(kit.read_text(config_path))
        except ValueError as error:
            raise kit.KitError('%s is not valid JSON: %s' % (config_path, error))
        if not isinstance(config, dict):
            raise kit.KitError('%s is not a JSON object.' % config_path)

    # Merge into the backends already configured: a re-run must not drop one.
    backends = {}
    if isinstance(config.get('backends'), dict):
        backends.update(config['backends'])
    if 'claude' not in backends:
        backends['claude'] = {'kind': 'subscription', 'tier': 'top'}
    if want_open_router:
        if has_key:
            backends['openrouter'] = {'kind': 'anthropic-api', 'tier': 'basic', 'baseUrl': 'https://openrouter.ai/api',
                                      'keyEnv': KEY_NAME, 'models': dict(OPEN_ROUTER_MODELS)}
            added.append('openrouter')
        else:
            missing.append({'backend': 'openrouter',
                            'need': 'Create a free key at openrouter.ai, then set %s (docs/backends.md#setting-the-key).' % KEY_NAME})
    if want_agy:
        if has_agy:
            backends['agy'] = {'kind': 'agy', 'tier': 'top', 'timeoutSeconds': 600, 'models': dict(AGY_MODELS)}
            added.append('agy')
        else:
            missing.append({'backend': 'agy', 'need': 'Install the Antigravity CLI (agy) so that it is on PATH, then run this step again.'})

    if added:
        config['backends'] = backends
        if not _is_true(config.get('routing')):
            config['routing'] = {'mode': 'volume'}
        # The layout ConvertTo-Json gave the file, so that a re-run changes only what it adds.
        text = kit.to_json(config).replace('\n', os.linesep)
        for char in '\u0085  ':
            text = text.replace(char, '\\u%04x' % ord(char))
        kit.write_text_atomic(config_path, text + '\n')

    return {'added': added, 'missing': missing}


def _flag(text):
    if text.lower() in ('true', '1'):
        return True
    if text.lower() in ('false', '0'):
        return False
    raise argparse.ArgumentTypeError('expected true or false')


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Writes the backend choice of the onboarding workflow step into the config.')
    parser.add_argument('--choice', default='claude', type=str.lower, choices=CHOICES)
    parser.add_argument('--config-path', required=True)
    parser.add_argument('--has-agy', type=_flag, help='Overrides the detection of agy on PATH (tests).')
    parser.add_argument('--has-key', type=_flag, help='Overrides the detection of the OpenRouter key (tests).')
    arguments = parser.parse_args(argv)
    try:
        result = onboard_backends(arguments.choice, arguments.config_path, arguments.has_agy, arguments.has_key)
    except kit.KitError as error:
        print(error, file=sys.stderr)
        return 1
    print(kit.to_json(result, indent=None))
    return 0


if __name__ == '__main__':
    sys.exit(main())
