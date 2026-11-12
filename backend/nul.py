"""F-26 / F-27: text that PostgreSQL (or the UTF-8 encoder) cannot take.

* U+0000 is never real text, and PostgreSQL refuses it in a string (the driver raises, the caller gets a 500).
* A lone surrogate (half of an emoji: a client that cuts a string in the middle of one, or a JSON escape such as "\\ud83d" with
  no partner) cannot be encoded to UTF-8 at all: the driver, the 422 answer and the log line raise, the caller gets a 500. It
  becomes U+FFFD, the replacement character, the way a decoder reads broken UTF-8."""
import re

_LONE_SURROGATE = re.compile("[\ud800-\udfff]")


def _walk(value, fix):
    """``value`` with ``fix`` applied to every string — nested lists, tuples and dicts included, dict keys too. What needs no
    change comes back as the very same object (a database parameter set is looked at for every statement)."""
    if isinstance(value, str):
        return fix(value)
    if isinstance(value, (list, tuple)):
        items = [_walk(v, fix) for v in value]
        if all(a is b for a, b in zip(items, value)):
            return value
        return tuple(items) if isinstance(value, tuple) else items
    if isinstance(value, dict):
        items = [(_walk(k, fix), _walk(v, fix)) for k, v in value.items()]
        if all(a is b and c is d for (a, c), (b, d) in zip(items, value.items())):
            return value
        return dict(items)
    return value


def _drop_nul(text: str) -> str:
    return text.replace("\x00", "") if "\x00" in text else text


def _drop_invalid(text: str) -> str:
    text = _drop_nul(text)
    return text if text.isascii() or not _LONE_SURROGATE.search(text) else _LONE_SURROGATE.sub("\ufffd", text)


def strip_nul(value):
    """``value`` without U+0000 in any string (see ``_walk``)."""
    return _walk(value, _drop_nul)


def clean_text(value):
    """``value`` without U+0000, and with every lone surrogate replaced by U+FFFD, in any string (see ``_walk``). This is what
    the database layer binds, what the working-time journal records and what an import reads."""
    return _walk(value, _drop_invalid)
