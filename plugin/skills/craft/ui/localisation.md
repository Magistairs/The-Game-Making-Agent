# ui: localisation

Making the game available in several languages: text tables, fonts, plurals, text
length, and right-to-left scripts.

## Design questions

- **Languages** at release and later; even with one language, prepare from the start.
- **Volume** of text ([game-design/narrative.md](../game-design/narrative.md)), which
  drives translation cost.
- **Scripts**: Latin only, or also Cyrillic, CJK, Arabic or Hebrew (fonts, right to left).
- **Translation source**: the user, volunteers, a service, or machine translation checked
  by a native speaker.

## Choosing a solution

- The engine's translation system when there is one (string tables, plurals, font
  fallbacks).
- Otherwise string tables in data files with the platform's plural and number formatting;
  a localisation library once plurals, genders or many languages add up.
- A file format that translators and their tools accept.

## Rules for the implementer

- Every player-facing string is a key in the string table from the first ticket; no
  text in code or scenes.
- Never build sentences by concatenation: use one string with named placeholders.
- Plurals and numbers go through the plural and number formatting of the stack.
- Layouts allow text at least 30 percent longer than English.
- Fonts cover the characters of every supported language.

## How to verify

- A test finds player-facing strings outside the tables, and keys missing in a
  language.
- A pseudo-language (longer strings with accents) is run and captured, to find clipped
  text.
- The quality of a translation is judged by a native speaker.
