"""Check literal toolchain programs and ticket commands without executing them."""
import argparse
import json
from pathlib import Path
import re
import shutil

import toolchain_line


# A script alone at the start of a line, following a verb, or invoked via an
# interpreter. Keep the quotes until the same tokenizer as toolchain.allow runs.
_EXT = r'(?:py|[mc]?js|sh|ps1|rb|pl|bat|cmd)'
_PATH = r"""(?:'[^'\r\n]+\.{0}'|"[^"\r\n]+\.{0}"|[\w.:/\\-]+\.{0}\b)""".format(_EXT)
# Consume separate values only for options known to take one. Keep every
# option and value in the command compared with the allowed prefixes.
_VALUE = r"""(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s`"'-][^\s`"']*)"""
_OPTION = r'-[\w.-]+(?:=[^\s`]+)?'
_INTERPRETER = (
    r'(?:(?:python[23]?|py)[ \t]+(?:(?:-(?:X|W|-check-hash-based-pycs)[ \t]+{0}|{1})[ \t]+)*'
    r'|(?:node|bash|sh|pwsh|powershell|ruby|perl)[ \t]+(?:{1}[ \t]+)*)'.format(_VALUE, _OPTION))
_COMMAND = re.compile(
    r'(?im)(?<![\w./\\-])'
    r'(?:(?:run|execute|invoke|launch|start|call)[ \t]+`?|'
    r'^[ \t]*(?:[-*][ \t]+)?(?:\[[ x]\][ \t]+)?`?|(?={0}))'
    r'((?:{0})?{1})'.format(_INTERPRETER, _PATH))
_ARGUMENT = re.compile(r"""[ \t]+("[^"\r\n]*"|'[^'\r\n]*'|[\w./:=+\\-]+)""")


def commands(body, allowed):
    for match in _COMMAND.finditer(body):
        command = match.group(1)
        words = toolchain_line.split(command)
        # Only consume arguments required by an otherwise matching prefix.
        # Leave punctuation and the rest of the criterion out of the command.
        pos = match.end()
        candidates = [prefix for prefix in allowed if prefix]
        while candidates and words not in candidates:
            candidates = [prefix for prefix in candidates if prefix[:len(words)] == words]
            arg = _ARGUMENT.match(body, pos)
            if not candidates or not arg:
                break
            token = arg.group(1).rstrip('.')
            if not token:
                break
            words.extend(toolchain_line.split(token))
            command += ' ' + token
            pos = arg.end()
        if words not in candidates:
            yield command


def warnings(chain, body, project):
    for key, line in chain.items():
        if not isinstance(line, str) or not line.strip():
            continue
        program = toolchain_line.split(line)[0]
        if not shutil.which(program, path=None) and not shutil.which(str(project / program)):
            yield 'Missing program for toolchain.{}: {}'.format(key, program)
    allowed = [toolchain_line.split(line, prefix=True) for line in chain.get('allow', [])]
    for command in dict.fromkeys(commands(body, allowed)):
        yield ('Outside toolchain.allow: {}. Change the criterion or handle this ticket '
               'in a session with the human.').format(command)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project', type=Path)
    parser.add_argument('body', type=Path)
    args = parser.parse_args()
    config = json.loads((args.project / '.tgma/config.json').read_text(encoding='utf-8-sig'))
    for warning in warnings(config.get('toolchain', {}), args.body.read_text(encoding='utf-8'), args.project):
        print(warning)
