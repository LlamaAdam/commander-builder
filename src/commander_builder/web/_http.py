"""Request-body helpers shared by the route blueprints.

Every mutating route used ``request.get_json(silent=True)`` and then
called ``.get`` on the result. A body that is valid JSON but not an
object (``[]``, ``5``, ``"x"``) has no ``.get``, and a field of the
wrong type (``{"name": 5}``) has no ``.strip``: both raised
``AttributeError`` and the client got Flask's HTML 500 page. The two
helpers here turn both into a JSON 400 the page can show.

``json_object`` keeps the message the routes already sent for a missing
or malformed body (``"expected JSON body"``), so existing clients and
tests see the same text.
"""
from __future__ import annotations

from typing import Any, Optional

from flask import jsonify, request


class BadField(ValueError):
    """A request field has the wrong type. ``create_app`` maps this to a
    JSON 400 carrying the message, so a route can simply let it rise."""


def json_object():
    """``(payload, None)`` when the body is a JSON object, else
    ``(None, (response, 400))``."""
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return None, (jsonify({"error": "expected JSON body"}), 400)
    return payload, None


def text_field(payload: dict, key: str, default: str = "") -> str:
    """``payload[key]`` as a string. ``None`` / absent gives ``default``;
    any other non-string raises ``BadField``."""
    value: Any = payload.get(key)
    if value is None:
        return default
    if not isinstance(value, str):
        raise BadField(f"{key} must be a string")
    return value


def optional_text_field(payload: dict, key: str) -> Optional[str]:
    """Like ``text_field`` but keeps ``None`` for an absent / null field."""
    value: Any = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise BadField(f"{key} must be a string")
    return value
