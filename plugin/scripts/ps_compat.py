"""PowerShell behaviours that the scripts ported from PowerShell reproduce, so that a port
reads the same files and takes the same decisions: JSON as ConvertFrom-Json reads it,
members read without regard to case, truth of a value, a value as text. Not ported from
one script: shared by the ports that need them."""
import kit

import json
import os
import re
import unicodedata


def _pairs_to_object(pairs):
    result = {}
    seen = {}
    for key, value in pairs:
        if key == '':
            raise ValueError('Cannot convert the JSON string because it contains an empty key.')
        if seen.setdefault(key.lower(), key) != key:
            raise ValueError('Cannot convert the JSON string because it contains keys with '
                             "different casing. The key that was attempted to be added to the "
                             "existing key '{}' was '{}'.".format(seen[key.lower()], key))
        result[key] = value
    return result


class _LenientReader:
    """Reads the texts that ConvertFrom-Json accepts and a strict JSON reader refuses:
    comments, single quotes, names without quotes, a comma before the closing bracket, a
    missing value in an array (null), a line end inside a text, octal and hexadecimal
    numbers, .5 and 1., undefined."""
    _NUMBER = re.compile(r'-?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$')
    _ESCAPES = {'"': '"', "'": "'", '\\': '\\', '/': '/', 'b': '\b', 'f': '\f', 'n': '\n', 'r': '\r', 't': '\t'}

    def __init__(self, text):
        self.text = text
        self.at = 0

    def fail(self, what):
        raise ValueError('Conversion from JSON failed: {} at position {}.'.format(what, self.at))

    def peek(self):
        return self.text[self.at] if self.at < len(self.text) else ''

    def skip_space(self, comments=True):
        text = self.text
        while self.at < len(text):
            character = text[self.at]
            if character in ' \t\r\n':
                self.at += 1
            elif character == '/' and comments:
                if text.startswith('/*', self.at):
                    end = text.find('*/', self.at + 2)
                    if end < 0:
                        self.fail('comment without an end')
                    self.at = end + 2
                elif text.startswith('//', self.at) and self.at + 2 < len(text):
                    self.at += 2
                    while self.at < len(text) and text[self.at] not in '\r\n':
                        self.at += 1
                else:
                    self.fail('unexpected character')
            else:
                return

    def read(self):
        self.skip_space()
        if self.at >= len(self.text):
            return None
        value = self.value()
        self.skip_space()
        if self.at < len(self.text):
            self.fail('text after the value')
        return value

    def value(self):
        character = self.peek()
        if character == '{':
            return self.object()
        if character == '[':
            return self.array()
        if character in ('"', "'"):
            return self.string()
        start = self.at
        while self.at < len(self.text) and self.text[self.at] not in ' \t\r\n,]}/':
            self.at += 1
        word = self.text[start:self.at]
        if word in ('true', 'false'):
            return word == 'true'
        if word in ('null', 'undefined'):
            return None
        if word in ('NaN', 'Infinity', '-Infinity'):
            return float(word)
        sign = -1 if word.startswith('-') else 1
        digits = word.lstrip('-') if sign < 0 and not word.startswith('--') else word
        if re.match('0[xX][0-9a-fA-F]+$', digits):
            return sign * int(digits[2:], 16)
        if re.match('0[0-9]+$', digits):
            if not re.match('[0-7]+$', digits):
                self.fail('number that is not octal')
            return sign * int(digits, 8)
        if not word or not self._NUMBER.match(word) or re.match('-?0[0-9]', word):
            self.fail('unexpected value')
        return int(word) if re.match('-?[0-9]+$', word) else float(word)

    def string(self):
        quote = self.text[self.at]
        self.at += 1
        parts = []
        while True:
            if self.at >= len(self.text):
                self.fail('text without an end')
            character = self.text[self.at]
            self.at += 1
            if character == quote:
                return ''.join(parts)
            if character != '\\':
                parts.append(character)
                continue
            escape = self.peek()
            self.at += 1
            if escape == 'u':
                code = self.text[self.at:self.at + 4]
                if not re.match('[0-9a-fA-F]{4}$', code):
                    self.fail('wrong \\u escape')
                self.at += 4
                parts.append(chr(int(code, 16)))
            elif escape in self._ESCAPES:
                parts.append(self._ESCAPES[escape])
            else:
                self.fail('wrong escape')

    def name(self):
        if self.peek() in ('"', "'"):
            return self.string()
        start = self.at
        while self.at < len(self.text) and (self.text[self.at].isalnum() or self.text[self.at] in '_$'):
            self.at += 1
        if self.at == start:
            self.fail('name expected')
        return self.text[start:self.at]

    def object(self):
        self.at += 1
        pairs = []
        while True:
            self.skip_space()
            if self.peek() == '}':
                self.at += 1
                return _pairs_to_object(pairs)
            name = self.name()
            self.skip_space(comments=False)
            if self.peek() != ':':
                self.fail('colon expected')
            self.at += 1
            self.skip_space()
            pairs.append((name, self.value()))
            self.skip_space()
            if self.peek() == ',':
                self.at += 1
            elif self.peek() != '}':
                self.fail('comma expected')

    def array(self):
        self.at += 1
        items = []
        while True:
            self.skip_space()
            if self.peek() == ']':
                self.at += 1
                return items
            if self.peek() == ',':
                # A missing value is null.
                self.at += 1
                items.append(None)
                continue
            items.append(self.value())
            self.skip_space()
            if self.peek() == ',':
                self.at += 1
            elif self.peek() != ']':
                self.fail('comma expected')


def parse_json(text):
    """A JSON text as ConvertFrom-Json reads it: leading byte order marks are dropped, an
    empty text gives None, the last value of a repeated key wins, and an empty key or two
    keys that differ only in case are an error (ValueError, as for any text that is not
    JSON). What a strict reader refuses and PowerShell accepts (comments, single quotes, a
    trailing comma) is read by _LenientReader."""
    text = ('' if text is None else str(text)).lstrip('﻿')
    if not text.strip():
        return None
    try:
        try:
            return json.loads(text, object_pairs_hook=_pairs_to_object)
        except json.JSONDecodeError:
            return _LenientReader(text).read()
    except RecursionError:
        raise ValueError('Conversion from JSON failed: too deeply nested.')


def read_all_text(path):
    """[IO.File]::ReadAllText for a UTF-8 file: the whole text, without a byte order mark,
    bytes that are not UTF-8 replaced. Raises OSError when the file cannot be read."""
    with open(path, 'r', encoding='utf-8-sig', errors='replace', newline='') as handle:
        return handle.read()


def get_member(data, name):
    """data.name as PowerShell reads a property of a parsed JSON object: the case of the
    name is ignored, and anything that is not an object has no property (None)."""
    if not isinstance(data, dict):
        return None
    if name in data:
        return data[name]
    lowered = name.lower()
    for key, value in data.items():
        if key.lower() == lowered:
            return value
    return None


def get_property(data, name):
    """$data.name as PowerShell evaluates it on a parsed JSON value: the property of an
    object, and for an array the values of the property of each of its objects (member
    enumeration). An object of the array without the property counts as null, an array
    inside the array is searched too, and a value that is an array gives its values. No
    value gives None, one value gives that value."""
    if not isinstance(data, list):
        return get_member(data, name)
    found = []

    def collect(items):
        for item in items:
            if isinstance(item, list):
                collect(item)
            elif isinstance(item, dict):
                value = get_member(item, name)
                if isinstance(value, list):
                    found.extend(value)
                else:
                    found.append(value)

    collect(data)
    if not found:
        return None
    return found[0] if len(found) == 1 else found


def has_member(data, name):
    """Whether a parsed JSON object has the property, case ignored."""
    if not isinstance(data, dict):
        return False
    lowered = name.lower()
    return any(key.lower() == lowered for key in data)


def is_true(value):
    """Whether PowerShell takes a parsed JSON value as true: not null, '', 0, false or an
    empty array; an array of one value counts as that value."""
    if isinstance(value, (list, tuple)):
        return is_true(value[0]) if len(value) == 1 else len(value) > 1
    if isinstance(value, dict):
        return True
    return bool(value)


def to_text(value):
    """[string]$value for a parsed JSON value."""
    if value is None:
        return ''
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return 'True' if value else 'False'
    if isinstance(value, (list, tuple)):
        return ' '.join(to_text(item) for item in value)
    if isinstance(value, dict):
        return '@{' + '; '.join('{}={}'.format(key, to_text(item)) for key, item in value.items()) + '}'
    return str(value)


def number_text(value):
    """A value of a JSON document as PowerShell prints it in a log line: 2 for 2.0 and
    1E-05 for 0.00001. The decimal separator is always a point."""
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() and abs(value) < 1e15 else repr(value).upper()
    return to_text(value)


def as_list(value):
    """@($value): an array stays, null gives nothing, any other value is one element."""
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def label_names(item):
    """The label names of an issue or a PR as text, '' for a label without a name."""
    return [to_text(get_member(label, 'name')) for label in as_list(get_member(item, 'labels'))]


# Characters that Python's case mapping joins with another one, and .NET's does not.
_ALONE_IGNORE_CASE = frozenset('\u0131\u017f\u0390\u1fd3\u03b0\u1fe3\ufb05\ufb06')


def _same_ignore_case(a, b):
    """Whether two characters are equal for .NET's OrdinalIgnoreCase. .NET compares the
    simple upper case of each character, which str.upper() gives except where the full
    upper case has several characters: there the title case is the simple one (U+1F80
    and the like). Measured over every character: the same answer as .NET, except for
    letters newer than Python's Unicode data."""
    if a == b:
        return True
    if a in _ALONE_IGNORE_CASE or b in _ALONE_IGNORE_CASE:
        return False
    upper_a, upper_b = a.upper(), b.upper()
    if upper_a == upper_b:
        return True
    if len(upper_a) != 1:
        upper_a = a.title() if len(a.title()) == 1 else a
    if len(upper_b) != 1:
        upper_b = b.title() if len(b.title()) == 1 else b
    return upper_a == upper_b


def equals_ignore_case(text, other):
    """text.Equals(other, OrdinalIgnoreCase): character by character, case ignored."""
    return len(text) == len(other) and all(_same_ignore_case(a, b) for a, b in zip(text, other))


def same_text(a, b):
    """Whether two values are the same text, case ignored."""
    return equals_ignore_case(to_text(a), to_text(b))


def has_text(values, text):
    """Whether one of the values is that text, case ignored."""
    return any(same_text(value, text) for value in values)


def starts_with_ignore_case(text, prefix):
    """text.StartsWith(prefix, OrdinalIgnoreCase): character by character, case ignored."""
    if len(text) < len(prefix):
        return False
    return all(_same_ignore_case(a, b) for a, b in zip(text, prefix))


# What .NET's String.Trim() removes: Char.IsWhiteSpace. Not the same set as str.strip(),
# which also removes the separators U+001C to U+001F.
DOTNET_WHITE_SPACE = ''.join(chr(code) for code in (
    list(range(0x09, 0x0E)) + [0x20, 0x85, 0xA0, 0x1680] + list(range(0x2000, 0x200B))
    + [0x2028, 0x2029, 0x202F, 0x205F, 0x3000]))


def trim(text):
    """text.Trim() as .NET does it."""
    return text.strip(DOTNET_WHITE_SPACE)


def wildcard_regex(pattern):
    """The regular expression of a rule where '*' stands for any text and every other
    character for itself: '^' + [regex]::Escape(rule) with each '\\*' turned into '.*' + '$'."""
    return '^' + '.*'.join(re.escape(piece) for piece in pattern.split('*')) + '$'


# The classes of .NET regular expressions, which differ from those of Python's re: \s is
# [\f\n\r\t\v\x85\p{Z}] (Python adds U+001C to U+001F), \w is [\p{L}\p{Mn}\p{Nd}\p{Pc}] of the
# basic plane (Python leaves the marks out and adds other numbers), and \b also counts the
# two zero-width joiners as word characters.
_SPACE_CLASS = '\\t-\\r \\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000'
_word_class = []


def _dotnet_word_class():
    if not _word_class:
        ranges = []
        start = None
        for code in range(0x10000):
            word = unicodedata.category(chr(code)) in ('Lu', 'Ll', 'Lt', 'Lm', 'Lo', 'Mn', 'Nd', 'Pc')
            if word and start is None:
                start = code
            elif not word and start is not None:
                ranges.append((start, code - 1))
                start = None
        if start is not None:
            ranges.append((start, 0xFFFF))
        _word_class.append(''.join(
            '\\u{:04x}'.format(first) if first == last else '\\u{:04x}-\\u{:04x}'.format(first, last)
            for first, last in ranges))
    return _word_class[0]


def regex(pattern):
    """A .NET regular expression as one for Python's re that matches the same text: \\w, \\W,
    \\s, \\S, \\b and \\B are written out as the character classes .NET gives them. The rest
    of the pattern is taken as is. A pattern that is run with -match or -replace still needs
    re.IGNORECASE, which reads two more letters than .NET as the same ('\u0131' as 'i' and
    '\u017f' as 's')."""
    out = []
    in_class = False
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if c == '\\' and i + 1 < len(pattern):
            escaped = pattern[i + 1]
            i += 2
            if escaped in 'wWsS':
                body = _dotnet_word_class() if escaped in 'wW' else _SPACE_CLASS
                if in_class:
                    if escaped in 'WS':
                        raise ValueError('\\{} inside a character class is not handled.'.format(escaped))
                    out.append(body)
                else:
                    out.append(('[^{}]' if escaped in 'WS' else '[{}]').format(body))
            elif escaped in 'bB' and not in_class:
                word = '[{}\\u200c\\u200d]'.format(_dotnet_word_class())
                boundary = '(?:(?<={0})(?!{0})|(?<!{0})(?={0}))'.format(word)
                out.append(boundary if escaped == 'b' else '(?!{})'.format(boundary))
            else:
                out.append('\\' + escaped)
            continue
        if in_class:
            if c == ']':
                in_class = False
        elif c == '[':
            in_class = True
            out.append(c)
            i += 1
            # A ']' right after '[' or '[^' is a character of the class.
            if pattern[i:i + 1] == '^':
                out.append('^')
                i += 1
            if pattern[i:i + 1] == ']':
                out.append('\\]')
                i += 1
            continue
        out.append(c)
        i += 1
    return ''.join(out)


def resolve_path(path):
    """(Resolve-Path -LiteralPath path).Path: the absolute form of a path that exists, with
    the separator it ends with, if any. FileNotFoundError when it does not exist."""
    if not os.path.exists(path):
        raise FileNotFoundError("Cannot find path '{}' because it does not exist.".format(path))
    full = os.path.abspath(path)
    if path[-1:] in ('/', os.sep) and not full.endswith(os.sep):
        full += os.sep
    return full


def unique(values):
    """Select-Object -Unique: the first of each value, case counted."""
    result = []
    for value in values:
        if value not in result:
            result.append(value)
    return result


def output_lines(text):
    """The lines of a command's output as PowerShell reads them: a line ends at a line feed,
    a carriage return or both, and at nothing else (str.splitlines also cuts at form feeds
    and at the Unicode line separators). The text after the last line end is a line unless
    it is empty."""
    lines = re.split('\r\n|\r|\n', text or '')
    if lines[-1] == '':
        lines.pop()
    return lines


def to_int(value):
    """[int]$value for a parsed JSON value: a number is rounded to the nearest even, a text
    is read as a number, true is 1. ValueError for what PowerShell cannot convert."""
    if value is None:
        return 0
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, str):
        text = trim(value)
        if not text:
            return 0
        if not text.isascii():
            raise ValueError('Cannot convert value "{}" to type "System.Int32".'.format(value))
        try:
            value = int(text, 16) if text.lower().startswith('0x') else (int(text) if re.match(r'^[+-]?\d+$', text) else float(text))
        except ValueError:
            raise ValueError('Cannot convert value "{}" to type "System.Int32".'.format(value))
    if isinstance(value, float):
        if value != value or value in (float('inf'), float('-inf')):
            raise ValueError('Cannot convert value "{}" to type "System.Int32".'.format(value))
        value = round(value)
    if not isinstance(value, int):
        raise ValueError('Cannot convert the "{}" value to type "System.Int32".'.format(to_text(value)))
    if not -2147483648 <= value <= 2147483647:
        raise ValueError('Cannot convert value "{}" to type "System.Int32".'.format(value))
    return value


def utf16(text):
    """The text with one character per UTF-16 unit, as .NET counts and matches characters:
    a character outside the basic plane becomes its two surrogates."""
    if all(character < '\U00010000' for character in text):
        return text
    data = text.encode('utf-16-le', 'surrogatepass')
    return ''.join(chr(data[index] | (data[index + 1] << 8)) for index in range(0, len(data), 2))


# Sort-Object -CaseSensitive follows the culture's collation, not the character codes.
# Measured with PowerShell 7: the order of the ASCII punctuation, then the digits, then the
# letters; and of the usual accents.
_SORT_SPACE = '\t\n\x0b\x0c\r'
_SORT_PUNCTUATION = ' _-,;:!?.\'"()[]{}@*/\\&#%`^+<=>|~$'
_SORT_MARKS = ('͏̲̓̓̔́́̀̀̆̂̌̊͂'
               '̸̧̨̈̈́̋̃̇̄')
_SORT_RANK = {character: rank for rank, character in enumerate(
    _SORT_SPACE + _SORT_PUNCTUATION + '0123456789abcdefghijklmnopqrstuvwxyz', 1)}
_SORT_MARK_RANK = {character: rank for rank, character in enumerate(_SORT_MARKS, 1)}


def sort_key(text):
    """The key that sorts texts as Sort-Object -CaseSensitive does: the letters first
    (case and accents ignored), then the accents, then lower case before upper case.
    Exact for ASCII; other characters come after the ASCII ones, by character code."""
    primary, secondary, tertiary = [], [], []
    for character in unicodedata.normalize('NFD', text):
        if unicodedata.combining(character):
            secondary.append(_SORT_MARK_RANK.get(character, 0x1000 + ord(character)))
            continue
        lower = character.lower()
        if lower in _SORT_RANK:
            primary.append(_SORT_RANK[lower])
        elif character < '\x80':
            continue  # A control character does not count.
        else:
            primary.append(0x1000 + ord(lower[0]))
        secondary.append(0)
        tertiary.append(0 if lower == character else 1)
    return (primary, secondary, tertiary)
