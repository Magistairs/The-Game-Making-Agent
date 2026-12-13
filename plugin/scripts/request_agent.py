"""Asks the runner to run one periodic agent at its next scheduler step, whatever its
thresholds say.

Writes the agent to <project-dir>/.tgma/state/agent-requests.json. The running runner picks
it up (docs/runner.md, Agent triggers); nothing is started here, and counters.json is not
touched. An unknown agent is refused.

    python3 plugin/scripts/request_agent.py --project-dir . --agent improver
"""
import kit

import argparse
import json
import os
import sys


def requests_path(project_dir):
    return os.path.join(kit.state_dir(project_dir), 'agent-requests.json')


def get_requested_agents(project_dir):
    """The names, in lower case, of the agents whose run is asked for and has not ended.
    Empty without a readable file."""
    try:
        return {name.lower() for name in kit.read_json(requests_path(project_dir))['agents']}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return set()


def request_agent(project_dir, agent):
    """Records the request and returns the line that tells so. An unknown agent, or a
    config that is not JSON, is a kit.KitError."""
    # The agents of trigger-defaults.json, then those that only triggers.<agent> of the config names.
    names = list(kit.read_json(os.path.join(kit.PLUGIN_ROOT, 'config', 'trigger-defaults.json')))
    config_path = kit.config_path(project_dir)
    if os.path.isfile(config_path):
        text = kit.read_text(config_path, '')
        try:
            config = json.loads(text) if text.strip() else None
        except ValueError as error:
            raise kit.KitError('%s is not valid JSON: %s' % (config_path, error))
        triggers = config.get('triggers') if isinstance(config, dict) else None
        if isinstance(triggers, dict):
            names += [name for name in triggers if name.lower() != 'auditor']
    if agent.lower() not in [name.lower() for name in names]:
        known = []
        for name in names:
            if name not in known:
                known.append(name)
        raise kit.KitError("Unknown agent '%s'. Known agents: %s." % (agent, ', '.join(known)))

    path = requests_path(project_dir)
    agents = {}
    try:
        previous = kit.read_json(path)
    except (OSError, ValueError):
        previous = None
    if isinstance(previous, dict) and isinstance(previous.get('agents'), dict):
        agents.update(previous['agents'])
    # A name already there keeps its spelling, as in the PowerShell table that ignored case.
    key = ([name for name in agents if name.lower() == agent.lower()] + [agent])[0]
    agents[key] = kit.format_time()
    kit.write_text_atomic(path, kit.to_json({'agents': agents}).replace('\n', os.linesep))
    return 'Requested the %s: it runs at the next scheduler step of the runner.' % agent


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Asks the runner to run one periodic agent at its next scheduler step.')
    parser.add_argument('--project-dir', required=True)
    parser.add_argument('--agent', required=True)
    arguments = parser.parse_args(argv)
    try:
        print(request_agent(arguments.project_dir, arguments.agent))
    except kit.KitError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
