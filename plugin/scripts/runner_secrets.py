"""Keep configured credentials out of agents and toolchain commands, even without telemetry."""
import os

import kit
import ps_compat
import redact

_HIDDEN = {}


def read_json(path):
    """The file as ConvertFrom-Json gives it to a variable: an array of one value is that
    value, an empty one is nothing."""
    data = ps_compat.parse_json(ps_compat.read_all_text(path))
    if isinstance(data, list) and len(data) < 2:
        return data[0] if data else None
    return data


def hide_secrets(project_dir):
    """Takes the variables named by telemetry.keyEnv and by the keyEnv of each backend out of
    the environment of this process, so no child inherits them. fetch_telemetry still reads
    its token, backend_key.py never reads the process environment, and redact knows the
    values. Pass the main checkout: a branch could name another variable. Does nothing when
    the config cannot be read (fetch_telemetry reports that)."""
    try:
        config = read_json(kit.config_path(project_dir))
    except (OSError, ValueError):
        return
    backends = ps_compat.get_property(config, 'backends')
    sections = [ps_compat.get_property(config, 'telemetry')]
    sections += backends.values() if isinstance(backends, dict) else []
    for section in sections:
        key_env = ps_compat.to_text(ps_compat.get_property(section, 'keyEnv')) if isinstance(section, dict) else ''
        secret = os.environ.pop(key_env, None) if key_env else None
        if secret:
            _HIDDEN[key_env] = secret
            redact.SECRETS.add(secret)


def runner_env():
    """The environment for another runner process (a lane, a restart): with what hide_secrets
    took out, which that process hides again at its start."""
    return dict(os.environ, **_HIDDEN)


def get_secret(name):
    return os.environ.get(name) or _HIDDEN.get(name)
