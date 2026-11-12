"""F-26: U+0000 is never real text, and PostgreSQL refuses it in a string (the driver raises, the caller gets a 500)."""


def strip_nul(value):
    """``value`` without U+0000 in any string — nested lists, tuples and dicts included, dict keys too. What holds no NUL
    comes back as the very same object (a database parameter set is looked at for every statement)."""
    if isinstance(value, str):
        return value.replace("\x00", "") if "\x00" in value else value
    if isinstance(value, (list, tuple)):
        items = [strip_nul(v) for v in value]
        if all(a is b for a, b in zip(items, value)):
            return value
        return tuple(items) if isinstance(value, tuple) else items
    if isinstance(value, dict):
        items = [(strip_nul(k), strip_nul(v)) for k, v in value.items()]
        if all(a is b and c is d for (a, c), (b, d) in zip(items, value.items())):
            return value
        return dict(items)
    return value
