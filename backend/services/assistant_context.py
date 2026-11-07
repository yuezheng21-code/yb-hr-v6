"""Bound parsed page context, not raw HTTP bodies or trusted business facts.

This is structural validation only. Free text still needs a separate outbound
privacy policy; accepting a value does not authenticate its contents or scope.
"""
import json
import math

ERROR = "助手页面上下文格式或大小不符合要求"
MAX_ITEMS = 60
MAX_STRING = 600
MAX_KEY = 120
MAX_DEPTH = 6
MAX_NODES = 1024
FIELDS = frozenset({"page", "path", "steps", "facts", "warnings"})
STEP_FIELDS = frozenset({"label", "sub", "state", "help"})


def validate_context(context, *, page="", path="", max_chars=12_000):
    """Return a bounded copy or a fixed error without reflecting input values."""
    def reject():
        raise ValueError(ERROR)

    if context is None:
        context = {}
    if type(context) is not dict or not context.keys() <= FIELDS:
        reject()
    value = {**context}
    value.setdefault("page", page)
    value.setdefault("path", path)
    for key, limit in (("page", 120), ("path", 160)):
        if value[key] is not None and (type(value[key]) is not str or len(value[key]) > limit):
            reject()
    steps, facts, warnings = (value.get(key) for key in ("steps", "facts", "warnings"))
    if steps is not None:
        if type(steps) is not list or len(steps) > MAX_ITEMS:
            reject()
        for step in steps:
            if type(step) is not dict or not step.keys() <= STEP_FIELDS:
                reject()
            if any(v is not None and type(v) is not str for k, v in step.items() if k != "sub"):
                reject()
            # Page subtitles may contain counts as well as text.
            if type(step.get("sub")) not in (str, int, float, bool, type(None)):
                reject()
    if facts is not None and type(facts) is not dict:
        reject()
    if warnings is not None and (type(warnings) is not list or len(warnings) > MAX_ITEMS
                                 or any(type(w) is not str for w in warnings)):
        reject()

    nodes = 0

    def copy(item, depth=0):
        nonlocal nodes
        nodes += 1
        if depth > MAX_DEPTH or nodes > MAX_NODES:
            reject()
        kind = type(item)
        if kind is dict:
            if len(item) > MAX_ITEMS or any(type(k) is not str or len(k) > MAX_KEY for k in item):
                reject()
            return {k: copy(v, depth + 1) for k, v in item.items()}
        if kind is list:
            if len(item) > MAX_ITEMS:
                reject()
            return [copy(v, depth + 1) for v in item]
        if kind is str:
            if len(item) > MAX_STRING:
                reject()
            return item
        if item is None or kind in (int, bool):
            return item
        if kind is float and math.isfinite(item):
            return item
        reject()

    result = copy(value)
    try:
        encoded = json.dumps(result, ensure_ascii=False, allow_nan=False)
    except (ValueError, TypeError, OverflowError):
        raise ValueError(ERROR) from None
    if len(encoded) > max_chars:
        reject()
    return result
