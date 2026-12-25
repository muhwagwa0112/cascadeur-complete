"""Settings window, Scene settings panel and tool windows of a running Cascadeur.

``csc`` can read a few settings but writes none, so three parts of the UI are
driven from the host:

* the Settings window, through its own Import/Export buttons. The export lists
  every setting with its type, range and choices, which makes it possible to
  validate a request first and to prove afterwards that nothing else changed.
* the Scene settings panel (environment light, composition layout), through the
  UI Automation values of its fields.
* toggled tool windows (Control picker), by looking at the open windows.

Clicks are posted to Cascadeur's window; they never move the mouse and need no
foreground window.
"""

from __future__ import annotations

import json
import math
import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from .uia import UIAutomationError, _native_cascadeur_handles, _press

# -- settings file ----------------------------------------------------------------------

_STRING, _BOOL, _INT, _FLOAT, _COLOR, _CHOICE = "0", "1", "2", "3", "4", "5"
_KINDS = {_STRING: "string", _BOOL: "bool", _INT: "int", _FLOAT: "float", _COLOR: "color", _CHOICE: "choice"}
_COLOR_PATTERN = re.compile(r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?$")

VIEW_MODES = {
    "View": "VIEW",
    "AutoPosing": "AUTOPOSING",
    "PointController": "POINT_CONTROLLER",
    "Controller": "CONTROLLER",
    "Joint": "JOINT",
    "Mesh": "MESH",
    "Rigging": "RIGGING",
}


@dataclass(frozen=True)
class Setting:
    path: str  # "SECTION/Key" with the names Cascadeur uses
    raw: str
    kind: str
    minimum: float | None = None
    maximum: float | None = None
    choices: tuple[str, ...] = ()

    @property
    def value(self) -> Any:
        if self.kind == "bool":
            return self.raw.casefold() == "true"
        if self.kind == "int":
            return int(_number(self.raw))
        if self.kind == "float":
            return _number(self.raw)
        if self.kind == "choice":
            index = int(_number(self.raw))
            return self.choices[index] if 0 <= index < len(self.choices) else index
        return self.raw

    def describe(self) -> dict[str, Any]:
        row: dict[str, Any] = {"value": self.value, "type": self.kind}
        if self.minimum is not None:
            row["range"] = [self.minimum, self.maximum]
        if self.choices and self.kind == "choice":
            row["choices"] = list(self.choices)
        return row

    def encode(self, value: Any) -> str:
        """Return the file representation of ``value`` or raise ValueError."""
        if self.kind == "bool":
            if not isinstance(value, bool):
                raise ValueError(f"{self.path} expects true or false")
            return "true" if value else "false"
        if self.kind in ("int", "float"):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
                raise ValueError(f"{self.path} expects a number")
            if self.kind == "int" and int(value) != value:
                raise ValueError(f"{self.path} expects an integer")
            if self.minimum is not None and not self.minimum <= value <= self.maximum:
                raise ValueError(f"{self.path} must lie in [{self.minimum:g}, {self.maximum:g}]")
            return str(int(value)) if self.kind == "int" else repr(float(value))
        if self.kind == "choice":
            names = [item.casefold() for item in self.choices]
            if str(value).casefold() not in names:
                raise ValueError(f"{self.path} must be one of: " + ", ".join(self.choices))
            return str(names.index(str(value).casefold()))
        text = str(value)
        if self.kind == "color" and not _COLOR_PATTERN.match(text):
            raise ValueError(f"{self.path} expects a color like #40cfff")
        if any(character in text for character in "\r\n\"\\;"):
            raise ValueError(f"{self.path} contains a character the settings file cannot hold")
        return text

    def holds(self, value: Any) -> bool:
        if self.kind == "float":
            return abs(self.value - float(value)) <= 1e-6 * max(1.0, abs(float(value)))
        if self.kind in ("choice", "color"):
            return str(self.value).casefold() == str(value).casefold()
        return self.value == value


def _number(raw: str) -> float:
    return float(raw.strip().rstrip("f") or 0)


def _lines(text: str) -> Iterator[tuple[int, str, str, str]]:
    """Yield (line index, section, key, raw value) for every entry."""
    section = ""
    for index, line in enumerate(text.splitlines()):
        if line.startswith("[") and line.endswith("]"):
            section = unquote(line[1:-1])
        elif "=" in line:
            key, raw = line.split("=", 1)
            yield index, section, unquote(key), raw


def parse_settings(text: str) -> dict[str, Setting]:
    values: dict[str, str] = {}
    extras: dict[str, dict[str, Any]] = {}
    for _index, section, key, raw in _lines(text):
        if key.startswith("extra\\"):
            encoded = (raw[1:-1] if raw.startswith('"') else raw).replace('\\"', '"')
            try:
                extras[f"{section}/{key[6:]}"] = json.loads(encoded)
            except ValueError:
                continue
        else:
            values[f"{section}/{key}"] = raw
    settings = {}
    for path, raw in values.items():
        extra = extras.get(path, {})
        kind = _KINDS.get(str(extra.get("SettingType")), "bool" if raw in ("true", "false") else "string")
        limits: tuple[float | None, float | None] = (None, None)
        if kind in ("int", "float") and len(extra.get("MinMaxValue") or ()) == 2:
            try:
                limits = (_number(extra["MinMaxValue"][0]), _number(extra["MinMaxValue"][1]))
            except ValueError:  # Cascadeur ships one malformed limit ("0.005.0")
                limits = (None, None)
        settings[path] = Setting(path, raw, kind, *limits, tuple(extra.get("StringsList") or ()))
    return settings


def replace_settings(text: str, requested: dict[str, Any]) -> str:
    """Return the exported file with only the requested values changed.

    The whole export is imported again: a file holding just the changed keys
    makes Cascadeur reset settings it does not find (the autosave folder).
    """
    settings = parse_settings(text)
    encoded = {}
    for path, value in requested.items():
        if path not in settings:
            raise KeyError(f"Unknown setting {path!r}; similar: " + (", ".join(similar(settings, path)) or "none"))
        encoded[path] = settings[path].encode(value)
    lines = text.splitlines()
    for index, section, key, _raw in list(_lines(text)):
        path = f"{section}/{key}"
        if path in encoded:
            lines[index] = lines[index].split("=", 1)[0] + "=" + encoded[path]
    return "\n".join(lines) + "\n"


def similar(settings: dict[str, Setting], query: str, limit: int = 8) -> list[str]:
    words = [item for item in re.split(r"[^a-z0-9]+", query.casefold()) if item]
    scored = [(sum(word in path.casefold() for word in words), path) for path in settings]
    return [path for score, path in sorted(scored, key=lambda item: (-item[0], item[1])) if score][:limit]


def requested_settings(arguments: dict[str, Any]) -> dict[str, Any]:
    """Resolve ``system.settings_set`` arguments to {setting path: value}.

    A feature bound to one viewport switch (shadows, bloom, ...) passes
    ``switch`` and takes ``enabled`` plus the view mode it applies to.
    """
    switch = arguments.get("switch")
    if switch is None:
        values = arguments.get("values")
        if not isinstance(values, dict) or not values:
            raise ValueError('values must map setting paths to values, e.g. {"POSTPROCESSING/BloomStrength": 0.2}')
        return {str(path): value for path, value in values.items()}
    enabled = arguments.get("enabled")
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be true or false")
    mode = next((name for name in VIEW_MODES if name.casefold() == str(arguments.get("mode", "View")).casefold()), None)
    if mode is None:
        raise ValueError("mode must be one of: " + ", ".join(VIEW_MODES))
    return {f"VIEW_STATE_SETTINGS_{VIEW_MODES[mode]}_MODE/{switch}": enabled}


# -- windows ----------------------------------------------------------------------------


def _user32():
    import ctypes

    return ctypes.windll.user32


def _main_handle() -> int:
    handles = _native_cascadeur_handles()
    if not handles:
        raise UIAutomationError("No visible Cascadeur window", not_running=True)
    return max(handles, key=lambda item: _area(item))


def _area(handle: int) -> int:
    left, top, right, bottom = _rectangle(handle)
    return max(0, right - left) * max(0, bottom - top)


def _rectangle(handle: int) -> tuple[int, int, int, int]:
    from ctypes import byref, wintypes

    rect = wintypes.RECT()
    _user32().GetWindowRect(handle, byref(rect))
    return rect.left, rect.top, rect.right, rect.bottom


def _wrapper(handle: int):
    from pywinauto import Desktop

    return Desktop(backend="uia").window(handle=handle).wrapper_object()


def _side_window(matches: Callable[[Any], bool]) -> int | None:
    """Find an open secondary Cascadeur window; they all share the title "Cascadeur"."""
    main = _main_handle()
    for handle in _native_cascadeur_handles():
        if handle != main and matches(_wrapper(handle)):
            return handle
    return None


def _names(wrapper, control_type: str) -> set[str]:
    return {item.window_text() for item in wrapper.descendants(control_type=control_type)}


def settings_window() -> int | None:
    return _side_window(lambda item: {"Import", "Export", "Reset to default"} <= _names(item, "Button"))


# Tool windows whose menu entry toggles them, recognized by their own controls.
TOOL_WINDOWS: dict[str, tuple[str, Callable[[Any], bool]]] = {
    "view.control_picker": (
        "Control picker",
        lambda window: _names(window, "MenuBar") - {""} == {"File", "Edit", "Help"},
    ),
    "view.node_editor": (
        "Node editor",
        lambda window: any(
            str(item.element_info.class_name).startswith("SplitView")
            for item in window.descendants(control_type="Pane")
        ),
    ),
}


def tool_window_open(operation: str) -> bool:
    return _side_window(TOOL_WINDOWS[operation][1]) is not None


def _wait(probe: Callable[[], Any], message: str, timeout: float = 10.0) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        found = probe()
        if found:
            return found
        if time.monotonic() >= deadline:
            raise UIAutomationError(message)
        time.sleep(0.1)


def wait_for_tool_window(operation: str, open_: bool, timeout: float = 5.0) -> None:
    name = TOOL_WINDOWS[operation][0]
    message = f"The {name} window did not " + ("open" if open_ else "close")
    _wait(lambda: tool_window_open(operation) == open_, message, timeout)


def _post_click(handle: int, x: int, y: int) -> None:
    """Click a screen point of a Cascadeur window without moving the mouse."""
    from ctypes import byref, wintypes

    user32 = _user32()
    point = wintypes.POINT(x, y)
    user32.ScreenToClient(handle, byref(point))
    position = (point.y & 0xFFFF) << 16 | (point.x & 0xFFFF)
    user32.PostMessageW(handle, 0x0200, 0, position)  # WM_MOUSEMOVE
    user32.PostMessageW(handle, 0x0201, 1, position)  # WM_LBUTTONDOWN
    time.sleep(0.03)
    user32.PostMessageW(handle, 0x0202, 0, position)  # WM_LBUTTONUP


def _click_control(handle: int, control) -> None:
    rect = control.rectangle()
    _post_click(handle, (rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)


# -- Settings window import/export ------------------------------------------------------


def _file_dialog(title: str) -> int:
    """The native file dialog of Cascadeur's own process with exactly this title."""
    import ctypes
    from ctypes import wintypes

    user32 = _user32()

    def owner(handle: int) -> int:
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(handle, ctypes.byref(pid))
        return pid.value

    process = owner(_main_handle())
    found: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def collect(handle, _lparam):
        if user32.IsWindowVisible(handle) and owner(handle) == process:
            text, name = ctypes.create_unicode_buffer(256), ctypes.create_unicode_buffer(64)
            user32.GetWindowTextW(handle, text, 256)
            user32.GetClassNameW(handle, name, 64)
            if text.value == title and name.value == "#32770":
                found.append(handle)
        return True

    user32.EnumWindows(collect, 0)
    return found[0] if found else 0


def _complete_dialog(title: str, path: Path) -> None:
    from pywinauto import Desktop

    dialog = _wait(lambda: _file_dialog(title), f"Expected file dialog did not appear: {title}")
    user32 = _user32()
    try:
        window = Desktop(backend="win32").window(handle=dialog)

        def fill() -> bool:
            # The dialog is visible before its controls accept input.
            with suppress(Exception):
                field = next(
                    item for item in window.descendants(class_name="Edit") if item.is_visible() and item.is_enabled()
                )
                field.set_edit_text(str(path))
                return field.window_text() == str(path)
            return False

        _wait(fill, f"{title} did not accept the file name")
        user32.PostMessageW(dialog, 0x0111, 1, 0)  # WM_COMMAND, IDOK
        _wait(lambda: not _file_dialog(title), f"{title} did not close after accepting the path")
    except Exception:
        user32.PostMessageW(dialog, 0x0111, 2, 0)  # IDCANCEL: never leave a modal dialog behind
        raise


def _button(handle: int, name: str):
    matches = [item for item in _wrapper(handle).descendants(control_type="Button") if item.window_text() == name]
    if len(matches) != 1:
        raise UIAutomationError(f"The Settings window does not expose exactly one {name!r} button")
    return matches[0]


def export_settings(folder: Path) -> str:
    window = settings_window()
    if window is None:
        raise UIAutomationError("The Settings window is not open")
    target = folder / f"settings-{time.time_ns()}.ini"
    _click_control(window, _button(window, "Export"))
    try:
        _complete_dialog("Export settings", target)
        _wait(lambda: target.is_file() and target.stat().st_size > 0, "Cascadeur wrote no settings file")
        return target.read_text(encoding="utf-8")
    finally:
        target.unlink(missing_ok=True)  # it lists local folders


def import_settings(folder: Path, text: str) -> None:
    window = settings_window()
    if window is None:
        raise UIAutomationError("The Settings window is not open")
    source = folder / f"settings-{time.time_ns()}.ini"
    source.write_text(text, encoding="utf-8", newline="\n")
    try:
        _click_control(window, _button(window, "Import"))
        _complete_dialog("Import settings", source)
        time.sleep(0.5)  # Cascadeur reads the file after its dialog closed
    finally:
        source.unlink(missing_ok=True)


def close_settings_window() -> None:
    window = settings_window()
    if window is not None:
        _user32().PostMessageW(window, 0x0010, 0, 0)  # WM_CLOSE
        _wait(lambda: settings_window() is None, "The Settings window did not close")


@contextmanager
def opened_settings_window() -> Iterator[None]:
    """Use the Settings window the bridge has just opened and close it afterwards."""
    _wait(settings_window, "The Settings window did not open")
    try:
        yield
    finally:
        close_settings_window()


def changed_settings(before: str, after: str) -> dict[str, tuple[Any, Any]]:
    old, new = parse_settings(before), parse_settings(after)
    return {
        path: (old[path].value if path in old else None, new[path].value if path in new else None)
        for path in sorted(set(old) | set(new))
        if (old[path].value if path in old else None) != (new[path].value if path in new else None)
    }


def apply_settings(folder: Path, requested: dict[str, Any]) -> dict[str, Any]:
    """Import the requested values and prove that exactly those settings hold.

    Any other difference restores the original export before failing.
    """
    folder.mkdir(parents=True, exist_ok=True)
    before = export_settings(folder)
    import_settings(folder, replace_settings(before, requested))
    after = export_settings(folder)
    observed = parse_settings(after)
    wrong = [path for path, value in requested.items() if not observed[path].holds(value)]
    changed = changed_settings(before, after)
    stray = sorted(set(changed) - set(requested))
    if wrong or stray:
        import_settings(folder, before)
        raise RuntimeError(
            "settings were restored: " + (f"not applied {wrong}" if wrong else f"other settings changed {stray[:10]}")
        )
    old = parse_settings(before)
    return {path: {"before": old[path].value, "after": observed[path].value} for path in requested}


def read_settings(folder: Path, query: str, limit: int = 100) -> dict[str, Any]:
    folder.mkdir(parents=True, exist_ok=True)
    settings = parse_settings(export_settings(folder))
    words = query.casefold().split()
    matches = {path: item for path, item in settings.items() if all(word in path.casefold() for word in words)}
    rows = {path: matches[path].describe() for path in sorted(matches)[:limit]}
    return {"settings": rows, "matched": len(matches), "total": len(settings), "truncated": len(matches) > limit}


# -- Scene settings panel ---------------------------------------------------------------

COMPOSITION_LAYOUTS = {"golden": "Golden", "diagonal": "Diagonal", "grid": "Grid"}
ENVIRONMENT_FIELDS = ("map", "rotation", "intensity", "direction", "color")


def _scene_settings_controls() -> tuple[int, list[Any]]:
    """Show the Scene settings tab and return its controls in layout order."""
    handle = _main_handle()
    wrapper = _wrapper(handle)

    def controls():
        items = wrapper.descendants()
        names = [item.window_text() for item in items]
        return items if all(name in names for name in COMPOSITION_LAYOUTS.values()) else None

    items = controls()
    if items is None:
        tabs = [item for item in wrapper.descendants(control_type="TabItem") if item.window_text() == "Scene settings"]
        if len(tabs) != 1:
            raise UIAutomationError("Cascadeur shows no Scene settings tab in the main window")
        _click_control(handle, tabs[0])
        items = _wait(controls, "The Scene settings panel did not load")
    return handle, items


def show_scene_settings() -> None:
    _scene_settings_controls()


def toggle_composition_layout(layout: str) -> None:
    """Switch one guide on or off; the first one switched on also shows the overlay."""
    if layout not in COMPOSITION_LAYOUTS:
        raise ValueError("layout must be one of: " + ", ".join(COMPOSITION_LAYOUTS))
    _handle, items = _scene_settings_controls()
    _press(next(item for item in items if item.window_text() == COMPOSITION_LAYOUTS[layout]))


def _environment_controls(items: list[Any]) -> dict[str, Any]:
    """Locate the Environment group: map, rotation, intensity and three direction fields.

    The fields carry no accessible names. The group is identified by its exact
    control sequence, which occurs once in the panel.
    """
    kinds = [item.element_info.control_type for item in items]
    pattern = ["Edit", "Slider", "Edit", "Slider", "Edit", "Edit", "Edit", "Edit"]
    starts = [index for index in range(len(kinds)) if kinds[index : index + len(pattern)] == pattern]
    if len(starts) != 1:
        raise UIAutomationError(f"The Environment settings were matched {len(starts)} times; expected once")
    group = items[starts[0] : starts[0] + len(pattern)]
    rows = [group[index].rectangle().top for index in (0, 2, 4, 5)]
    if rows != sorted(set(rows)) or len({item.rectangle().top for item in group[5:]}) != 1:
        raise UIAutomationError("The Environment settings layout differs from the verified one")
    return {"map": group[0], "rotation": group[2], "intensity": group[4], "direction": group[5:]}


def validate_environment(field: str, value: Any) -> Any:
    """Normalize one environment value or raise ValueError."""

    def number(item: Any) -> float:
        if isinstance(item, bool) or not isinstance(item, (int, float)) or item != item:
            raise ValueError(f"{field} expects numbers")
        return float(item)

    if field == "rotation":
        if not 0.0 <= number(value) <= 360.0:
            raise ValueError("rotation must lie in [0, 360] degrees")
        return number(value)
    if field == "intensity":
        if not 0.0 <= number(value) <= 1.0:
            raise ValueError("intensity must lie in [0, 1]")
        return number(value)
    if field == "direction":
        if not isinstance(value, (list, tuple)) or len(value) != 3 or not any(number(item) for item in value):
            raise ValueError("direction must be a non-zero [x, y, z]")
        return [number(item) for item in value]
    if field == "color":
        if not re.fullmatch(r"#?[0-9a-fA-F]{6}", str(value)):
            raise ValueError("color must be a hex color like #e5e5e5")
        return str(value).lstrip("#").lower()
    if field == "map":
        return str(value)
    raise ValueError("field must be one of: " + ", ".join(ENVIRONMENT_FIELDS))


def _set_field(control, text: str) -> None:
    control.iface_value.SetValue(text)
    time.sleep(0.2)
    shown = control.window_text()
    try:
        accepted = abs(float(shown) - float(text)) < 1e-3
    except ValueError:
        accepted = shown.replace("\\", "/").casefold() == text.replace("\\", "/").casefold()
    if not accepted:
        raise UIAutomationError(f"The field shows {shown!r} instead of {text!r}")


def set_environment(field: str, value: Any) -> None:
    value = validate_environment(field, value)
    handle, items = _scene_settings_controls()
    controls = _environment_controls(items)
    if field == "direction":
        for control, item in zip(controls["direction"], value, strict=True):
            _set_field(control, f"{item:g}")
    elif field == "color":
        _type_environment_color(handle, items, controls, value)
    else:
        _set_field(controls[field], value if field == "map" else f"{value:g}")


def _type_environment_color(handle: int, items: list[Any], controls: dict[str, Any], color: str) -> None:
    """Type into the hex field, the one Environment row without accessibility.

    It sits between the rotation and intensity rows, one swatch to the right of
    the column's left edge. The group must be on screen and expanded for a click
    to reach it; the caller proves the result from the saved scene.
    """
    user32 = _user32()
    tab = next(item for item in items if item.window_text() == "Scene settings").rectangle()
    bars = [item.rectangle() for item in items if item.element_info.control_type == "ScrollBar"]
    bars = [bar for bar in bars if bar.left >= tab.left and bar.top >= tab.bottom and bar.right - bar.left < 20]
    if not bars:
        raise UIAutomationError("The Scene settings panel shows no scroll bar to locate its visible area")
    panel = min(bars, key=lambda bar: bar.top)
    top, bottom = panel.top, panel.bottom

    def scroll(notches: int) -> None:
        x, y = controls["map"].rectangle().left - 60, (top + bottom) // 2
        for _ in range(abs(notches)):
            delta = (120 if notches > 0 else -120) & 0xFFFF
            user32.PostMessageW(handle, 0x020A, delta << 16, (y & 0xFFFF) << 16 | (x & 0xFFFF))
            time.sleep(0.03)
        time.sleep(0.25)

    def visible() -> bool:
        return top <= controls["map"].rectangle().top - 40 and controls["direction"][0].rectangle().bottom <= bottom

    for _attempt in range(40):
        if visible():
            break
        scroll(1 if controls["map"].rectangle().top - 40 < top else -1)
    else:
        raise UIAutomationError("The Environment settings could not be scrolled into view")
    following = items[items.index(controls["direction"][-1]) + 1]
    if following.rectangle().top < controls["direction"][0].rectangle().bottom:  # rows overlap: collapsed
        header = controls["map"].rectangle()
        _post_click(handle, header.left - 200, header.top - 30)
        time.sleep(0.5)
    rotation, intensity = controls["rotation"].rectangle(), controls["intensity"].rectangle()
    y = (rotation.bottom + intensity.top) // 2
    _post_click(handle, controls["map"].rectangle().left + 66, y)
    time.sleep(0.2)

    def key(code: int) -> None:
        user32.PostMessageW(handle, 0x0100, code, 0)  # WM_KEYDOWN
        user32.PostMessageW(handle, 0x0101, code, 0)  # WM_KEYUP
        time.sleep(0.05)  # Cascadeur drops keys posted back to back

    key(0x23)  # End; a double click would select only part of a mixed hex word
    for _ in range(6):
        key(0x08)  # Backspace
    for character in color:
        user32.PostMessageW(handle, 0x0102, ord(character), 0)  # WM_CHAR
        time.sleep(0.05)
    key(0x0D)  # Enter commits the field
    time.sleep(0.3)


def environment_matches(field: str, value: Any, saved: dict[str, Any]) -> bool:
    """Compare a requested value with ``scene_settings.json`` of the saved scene."""
    value = validate_environment(field, value)
    if field == "map":
        return Path(str(saved.get("Environment") or "")) == Path(value) if value else not saved.get("Environment")
    if field == "intensity":  # stored in lux; the panel's 0..1 maps to 0..200000
        return abs(float(saved["LightIntensity"]) - value * 200000.0) <= 200.0
    if field == "direction":
        observed = [float(saved["LightDirection"][axis]) for axis in "xyz"]
        length = math.sqrt(sum(item * item for item in value))  # stored as a unit vector
        value = [item / length for item in value]
        return all(abs(left - right) <= 1e-3 for left, right in zip(observed, value, strict=True))
    if field == "color":
        observed = [round(float(saved["LightColor"][axis]) * 255) for axis in "xyz"]
        return all(abs(left - int(value[index * 2 : index * 2 + 2], 16)) <= 1 for index, left in enumerate(observed))
    raise ValueError("rotation is not stored in the scene file")
