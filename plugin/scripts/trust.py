"""One rule for every script that gives GitHub text to an agent (ticket file, designer,
improver, triage and present briefs): whether an issue or comment body is trusted human text
(see docs/runner.md, Trusted text).

  its author association is OWNER, MEMBER or COLLABORATOR, and
  it carries no agent-text marker.

The runner posts agent-written text under the owner's account, so the author alone proves
nothing. Untrusted bodies are left out, never wrapped.
"""

import kit

TRUSTED_ASSOCIATIONS = ('OWNER', 'MEMBER', 'COLLABORATOR')
# Markers of runner-posted agent text. Add one here when the runner posts new agent text.
AGENT_TEXT_MARKERS = ('<!-- tgma:design-questions -->',)


def _field(item, name):
    if isinstance(item, dict):
        return item.get(name)
    return getattr(item, name, None)


def get_item_association(item):
    """The author association of a REST item (author_association) or a gh one (authorAssociation)."""
    for name in ('author_association', 'authorAssociation'):
        value = _field(item, name)
        if value is not None:
            return str(value)
    return ''


def test_agent_text(body):
    """True if the body carries the marker of agent-written text (also under the old name)."""
    return any(kit.has_marker(body, marker) for marker in AGENT_TEXT_MARKERS)


def test_trusted_association(item, associations=None):
    """True if the author of an issue, comment or review is an owner, member or collaborator."""
    if item is None:
        return False
    names = TRUSTED_ASSOCIATIONS if associations is None else associations
    return get_item_association(item).upper() in [str(name).upper() for name in names]


def test_trusted_text(item, associations=None):
    """True if the body of the item is trusted human text. Use it before giving a body to an agent."""
    if not test_trusted_association(item, associations):
        return False
    body = _field(item, 'body')
    return not test_agent_text('' if body is None else str(body))
