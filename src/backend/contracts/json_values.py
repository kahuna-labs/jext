from __future__ import annotations

from typing import Union

from typing_extensions import TypeAliasType

# Dictionary keys may be omitted or explicitly associated with None.
JsonValue = TypeAliasType("JsonValue", Union[
    None,
    bool,
    int,
    float,
    str,
    list["JsonValue"],
    dict[str, "JsonValue"],
])

# TypeScript's readonly modifiers describe access to JSON arrays and objects;
# their Python wire representations remain lists and dictionaries.
BrowserJsonValue = TypeAliasType("BrowserJsonValue", Union[
    None,
    bool,
    int,
    float,
    str,
    list["BrowserJsonValue"],
    dict[str, "BrowserJsonValue"],
])
