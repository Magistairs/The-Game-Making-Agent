"""The human notes of a project: quick remarks waiting for the designer to turn them into
tickets.

The store is <project_dir>/.tgma/state/notes.json (local, not versioned): a list of
{ id, createdAt, text }, only for notes not yet turned into tickets. UTF-8 without BOM,
written to a temporary file and renamed, so a concurrent reader never sees half a file.

--add TEXT     stores a note and prints it as JSON.
--list         prints the notes as JSON, newest first.
--remove ID    removes a note (nothing happens for an unknown id).
--project-dir  Root of the project. Default: the current directory.
"""
import kit

import argparse
import json
import os
import sys
import uuid


def _truthy(value):
    """What PowerShell takes as true."""
    if isinstance(value, dict):
        return True
    if isinstance(value, list):
        return _truthy(value[0]) if len(value) == 1 else bool(value)
    return bool(value)


def _id(note):
    value = note.get('id') if isinstance(note, dict) else None
    return value.lower() if isinstance(value, str) else value


def get_notes_path(project_dir):
    return kit.project_path(project_dir, 'state', 'notes.json')


def read_notes(file):
    """The notes in the order they were added. A missing or unreadable file is an empty
    store."""
    if not os.path.isfile(file):
        return []
    try:
        notes = json.loads((kit.read_text(file) or '').lstrip('﻿'))
    except Exception:
        return []
    if not isinstance(notes, list):
        notes = [notes]
    return [note for note in notes if _truthy(note)]


def save_notes(file, notes):
    kit.write_text_atomic(file, kit.to_json(list(notes)))


def notes(project_dir='.', add=None, list=False, remove=None):
    """Runs one command and returns the text to print, or None for a removal."""
    if not os.path.exists(project_dir):
        raise kit.KitError("Cannot find path '{}' because it does not exist.".format(project_dir))
    file = get_notes_path(os.path.abspath(project_dir))
    if add is not None:
        if not add.strip():
            raise kit.KitError('The note is empty.')
        note = {'id': uuid.uuid4().hex[:8],
                'createdAt': kit.format_time(kit.utc_now().replace(microsecond=0)),
                'text': add.strip()}
        save_notes(file, read_notes(file) + [note])
        return kit.to_json(note)
    if remove is not None:
        save_notes(file, [note for note in read_notes(file) if _id(note) != remove.lower()])
        return None
    if list:
        return kit.to_json(read_notes(file)[::-1])
    raise kit.KitError('Use --add <text>, --list or --remove <id>.')


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--project-dir', default='.')
    parser.add_argument('--add')
    parser.add_argument('--list', action='store_true')
    parser.add_argument('--remove')
    options = parser.parse_args(argv)
    try:
        text = notes(options.project_dir, options.add, options.list, options.remove)
    except kit.KitError as error:
        print(error, file=sys.stderr)
        return 1
    if text is not None:
        print(text)
    return 0


if __name__ == '__main__':
    sys.exit(main())
