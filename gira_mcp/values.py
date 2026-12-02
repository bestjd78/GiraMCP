"""Wertprüfung vor dem Schreiben.

Die Gira-Doku (v3 §10.2) nennt pro Datenpunkt nur den Typ, keine Zahlenbereiche. Die Bereiche hier sind die
konservative Lesart der Typnamen; unbekannte oder nicht unterstützte Typen werden abgelehnt.
"""
from __future__ import annotations

import math
from typing import Any

_BOOL = {"true": 1, "false": 0, "1": 1, "0": 0, "on": 1, "off": 0, "ein": 1, "aus": 0}
BOOL_TYPES = {"Bool", "Switch", "Binary", "Trigger", "UpDown"}  # 0/1
INT_RANGES = {"Byte": (0, 255), "DWord": (0, 2**32 - 1)}
FLOAT_RANGES = {"Percent": (0.0, 100.0)}
FLOAT_FREE = {"Float", "Temperature", "Lux"}
SUPPORTED = BOOL_TYPES | set(INT_RANGES) | set(FLOAT_RANGES) | FLOAT_FREE | {"Integer"}


def _num(value: Any, type_: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"Typ {type_} erwartet eine Zahl, kein true/false")
    try:
        x = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"Typ {type_} erwartet eine Zahl, erhalten: {value!r}") from None
    if not math.isfinite(x):
        raise ValueError("Wert muss endlich sein")
    return x


def coerce(type_: str | None, value: Any) -> int | float:
    """Liefert den JSON-Wert für PUT /values/<uid> oder wirft ValueError."""
    if type_ is None:
        raise ValueError("Datentyp des Datenpunkts ist nicht aus der Kanaldefinition bekannt -> Schreiben abgelehnt")
    if type_ not in SUPPORTED:
        raise ValueError(f"Datentyp {type_} wird vom Schreibtool nicht unterstützt")
    if type_ in BOOL_TYPES:
        key = str(value).strip().lower() if not isinstance(value, bool) else str(value).lower()
        if key in _BOOL:
            return _BOOL[key]
        raise ValueError(f"Typ {type_} erlaubt nur 0/1 bzw. true/false, erhalten: {value!r}")
    x = _num(value, type_)
    if type_ in INT_RANGES:
        lo, hi = INT_RANGES[type_]
        if x != int(x) or not lo <= x <= hi:
            raise ValueError(f"Typ {type_} erlaubt nur ganze Zahlen von {lo} bis {hi}, erhalten: {value!r}")
        return int(x)
    if type_ in FLOAT_RANGES:
        lo, hi = FLOAT_RANGES[type_]
        if not lo <= x <= hi:
            raise ValueError(f"Typ {type_} erlaubt nur {lo:g} bis {hi:g}, erhalten: {value!r}")
    if type_ == "Integer" and x != int(x):
        raise ValueError(f"Typ Integer erwartet eine ganze Zahl, erhalten: {value!r}")
    return int(x) if x == int(x) else x
