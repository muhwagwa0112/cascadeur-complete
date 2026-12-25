from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from .paths import RuntimePaths


class UIAutomationError(RuntimeError):
    def __init__(
        self, message: str, *, not_running: bool = False, timed_out: bool = False, license_gated: bool = False
    ):
        super().__init__(message)
        self.not_running = not_running
        self.timed_out = timed_out
        self.license_gated = license_gated


@dataclass(frozen=True)
class TriggerEvidence:
    window_title: str
    menu_path: tuple[str, ...]
    automation_id: str
    invoked_at: float


@dataclass(frozen=True)
class ModalEvidence:
    window_title: str
    button: str
    dismissed_at: float


@dataclass(frozen=True)
class FileDialogEvidence:
    action_id: str
    options_title: str | None
    dialog_title: str
    file_name_automation_id: str
    accept_automation_id: str
    file_type: str | None
    completed_at: float


_CASCADEUR_HANDLE: int | None = None
_PROCESS_PENDING_POINTS: tuple[int, tuple[int, int], tuple[int, int], tuple[int, int], tuple[int, int]] | None = None


def _is_cascadeur_window_title(title: str) -> bool:
    normalized = title.strip().casefold()
    return normalized == "cascadeur" or normalized.endswith(" - cascadeur")


def _press(control) -> str:
    """Press a dialog control without requiring the foreground window.

    Cascadeur's QML buttons and native dialog buttons expose UIA InvokePattern,
    and list items expose SelectionItemPattern; neither needs focus, so dialogs
    can be answered while the MCP client stays in front (Windows refuses to
    hand the foreground to a background process). The physical click remains
    the fallback for controls that expose neither pattern. Callers still verify
    the dialog's own postcondition (it closed, the item is selected).
    """
    wrapper = control.wrapper_object() if hasattr(control, "wrapper_object") else control
    with suppress(Exception):
        wrapper.invoke()
        return "invoke"
    with suppress(Exception):
        wrapper.select()
        return "select"
    wrapper.click_input()
    return "click"


def _post_default_action(dialog) -> bool:
    """Send IDOK to a native dialog, which runs its default button without focus."""
    import ctypes

    wrapper = dialog.wrapper_object() if hasattr(dialog, "wrapper_object") else dialog
    handle = int(getattr(wrapper, "handle", 0) or 0)
    if not handle:
        return False
    user32 = ctypes.windll.user32
    return bool(user32.PostMessageW(handle, 0x0111, 1, 0))  # WM_COMMAND, IDOK


def _native_cascadeur_handles() -> list[int]:
    """Find visible Cascadeur top-level windows without scanning the UIA tree."""
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
    except (AttributeError, ImportError):  # pragma: no cover - Windows runtime path
        return []

    handles: list[int] = []
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    @callback_type
    def collect(handle, _lparam):
        if not user32.IsWindowVisible(handle):
            return True
        length = user32.GetWindowTextLengthW(handle)
        if length <= 0:
            return True
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(handle, buffer, length + 1)
        if _is_cascadeur_window_title(buffer.value):
            handles.append(int(handle))
        return True

    user32.EnumWindows(collect, 0)
    return handles


def _native_window_title(handle: int) -> str:
    import ctypes

    user32 = ctypes.windll.user32
    length = user32.GetWindowTextLengthW(handle)
    if length <= 0:
        return ""
    buffer = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(handle, buffer, length + 1)
    return buffer.value


def cascadeur_window_titles() -> list[str]:
    """Return visible Cascadeur window titles using only bounded Win32 calls."""
    try:
        import ctypes

        user32 = ctypes.windll.user32
    except (AttributeError, ImportError):  # pragma: no cover - Windows runtime path
        return []
    titles = []
    for handle in _native_cascadeur_handles():
        length = user32.GetWindowTextLengthW(handle)
        if length <= 0:
            continue
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(handle, buffer, length + 1)
        if _is_cascadeur_window_title(buffer.value):
            titles.append(buffer.value)
    return titles


def active_scene_title() -> str | None:
    """Return the scene path/name shown by the main Cascadeur window title."""
    titles = cascadeur_window_titles()
    if not titles:
        return None
    suffix = " - Cascadeur"
    title = max(titles, key=len)
    if title.strip().casefold() == "cascadeur":
        return ""  # an untitled scene (or the home screen) shows no document label
    if not title.endswith(suffix):
        return None
    return title[: -len(suffix)].lstrip("*").strip()


def capture_window_sample(columns: int = 160, rows: int = 90) -> list[int] | None:
    """Capture the main Cascadeur window and return per-cell brightness extremes.

    The window draws itself into a bitmap, so it neither needs the foreground nor
    picks up another application that covers it.
    """
    import ctypes
    from ctypes import wintypes

    handles = _native_cascadeur_handles()
    if not handles:
        return None
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    handle = max(handles, key=lambda item: user32.GetWindowTextLengthW(item))
    if user32.IsIconic(handle):
        user32.ShowWindow(handle, 4)  # SW_SHOWNOACTIVATE: a minimized window has no content
        time.sleep(0.5)
    rect = wintypes.RECT()
    user32.GetWindowRect(handle, ctypes.byref(rect))
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if width <= 0 or height <= 0:
        return None
    screen = user32.GetDC(0)
    memory = gdi32.CreateCompatibleDC(screen)
    bitmap = gdi32.CreateCompatibleBitmap(screen, width, height)
    previous = gdi32.SelectObject(memory, bitmap)
    try:
        if not user32.PrintWindow(handle, memory, 2):  # PW_RENDERFULLCONTENT
            return None

        class BitmapInfoHeader(ctypes.Structure):
            _fields_ = [
                ("biSize", wintypes.DWORD),
                ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD),
            ]

        header = BitmapInfoHeader()
        header.biSize = ctypes.sizeof(BitmapInfoHeader)
        header.biWidth = width
        header.biHeight = -height
        header.biPlanes = 1
        header.biBitCount = 32
        buffer = ctypes.create_string_buffer(width * height * 4)
        gdi32.GetDIBits(memory, bitmap, 0, height, buffer, ctypes.byref(header), 0)
    finally:
        gdi32.SelectObject(memory, previous)
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(memory)
        user32.ReleaseDC(0, screen)
    # Per cell, keep the brightest and darkest green-channel value. A thin
    # overlay line (trajectory, grid, composition guide) changes a cell's
    # extremes even though point sampling of the cell centre would miss it.
    green = buffer.raw[1::4]
    maxima, minima = [], []
    for row in range(rows):
        top, bottom = int(row * height / rows), max(int(row * height / rows) + 1, int((row + 1) * height / rows))
        for column in range(columns):
            left = int(column * width / columns)
            right = max(left + 1, int((column + 1) * width / columns))
            high, low = 0, 255
            for y in range(top, bottom):
                segment = green[y * width + left : y * width + right]
                high, low = max(high, max(segment)), min(low, min(segment))
            maxima.append(high)
            minima.append(low)
    return maxima + minima


def lasting_change(
    before: list[int] | None,
    capture: Callable[[], list[int] | None] = capture_window_sample,
    *,
    threshold: int = 24,
    seconds: float = 8.0,
    obvious: float = 0.02,
) -> float:
    """Return the fraction of samples that changed since ``before`` and stay changed.

    A trajectory mode or a guide changes only a few cells, while Cascadeur's
    notification popup covers about half a percent of the window and comes and
    goes every few seconds. A change too large for the popup counts at once; a
    smaller one has to hold for longer than the popup stays in either state.
    """
    changed: set[int] | None = None
    deadline = time.monotonic() + seconds
    while True:
        after = capture()
        if not before or not after or len(before) != len(after):
            return 0.0
        pairs = enumerate(zip(before, after, strict=True))
        now = {index for index, (old, new) in pairs if abs(old - new) > threshold}
        if len(now) >= obvious * len(before):
            return len(now) / len(before)
        changed = now if changed is None else changed & now
        if not changed or time.monotonic() >= deadline:
            return len(changed) / len(before)
        time.sleep(0.5)


def cycle_scene_tab() -> None:
    """Select the next scene tab through the UI (Ctrl+Tab).

    Cascadeur's tab bar re-asserts its own selection after a Python command
    returns, so an activation made through SceneManager inside a command does
    not persist. A UI-level chord changes the tab bar selection itself.
    """
    import ctypes

    handles = _native_cascadeur_handles()
    if not handles:
        raise UIAutomationError("No visible Cascadeur window", not_running=True)
    user32 = ctypes.windll.user32
    handle = max(handles, key=lambda item: user32.GetWindowTextLengthW(item))
    for _attempt in range(3):
        user32.ShowWindow(handle, 9)  # SW_RESTORE
        user32.BringWindowToTop(handle)
        user32.SetForegroundWindow(handle)
        time.sleep(0.3)
        if int(user32.GetForegroundWindow()) == handle:
            break
    else:
        raise UIAutomationError("Cascadeur could not become the foreground window")
    user32.keybd_event(0x11, 0, 0, 0)  # VK_CONTROL down
    user32.keybd_event(0x09, 0, 0, 0)  # VK_TAB down
    user32.keybd_event(0x09, 0, 0x0002, 0)
    user32.keybd_event(0x11, 0, 0x0002, 0)


def _active_tab_span(pixels: list[tuple[int, int, int]]) -> tuple[int, int] | None:
    """Locate Cascadeur 2026.1's active scene-tab background in a screen row."""
    indices = [index for index, (red, green, blue) in enumerate(pixels) if red == green == blue and 56 <= red <= 64]
    if not indices:
        return None
    clusters: list[list[int]] = [[indices[0]]]
    for index in indices[1:]:
        if index - clusters[-1][-1] > 45:
            clusters.append([index])
        else:
            clusters[-1].append(index)
    candidates = [cluster for cluster in clusters if cluster[-1] - cluster[0] >= 80 and len(cluster) >= 35]
    if not candidates:
        return None
    selected = max(candidates, key=lambda cluster: (len(cluster), cluster[-1] - cluster[0]))
    return selected[0], selected[-1]


def _capture_screen_row(left: int, top: int, width: int) -> list[tuple[int, int, int]]:
    """Capture one BGRA screen row with GDI, avoiding a Pillow dependency."""
    import ctypes
    from ctypes import wintypes

    class BitmapInfoHeader(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    class BitmapInfo(ctypes.Structure):
        _fields_ = [("bmiHeader", BitmapInfoHeader), ("bmiColors", wintypes.DWORD * 3)]

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    handle_type = ctypes.c_void_p
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = handle_type
    user32.ReleaseDC.argtypes = [wintypes.HWND, handle_type]
    gdi32.CreateCompatibleDC.argtypes = [handle_type]
    gdi32.CreateCompatibleDC.restype = handle_type
    gdi32.CreateCompatibleBitmap.argtypes = [handle_type, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = handle_type
    gdi32.SelectObject.argtypes = [handle_type, handle_type]
    gdi32.SelectObject.restype = handle_type
    gdi32.BitBlt.argtypes = [
        handle_type,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        handle_type,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.DWORD,
    ]
    gdi32.BitBlt.restype = wintypes.BOOL
    gdi32.GetDIBits.argtypes = [
        handle_type,
        handle_type,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.c_void_p,
        ctypes.POINTER(BitmapInfo),
        wintypes.UINT,
    ]
    gdi32.GetDIBits.restype = ctypes.c_int
    gdi32.DeleteObject.argtypes = [handle_type]
    gdi32.DeleteObject.restype = wintypes.BOOL
    gdi32.DeleteDC.argtypes = [handle_type]
    gdi32.DeleteDC.restype = wintypes.BOOL
    screen_dc = user32.GetDC(0)
    memory_dc = gdi32.CreateCompatibleDC(screen_dc)
    bitmap = gdi32.CreateCompatibleBitmap(screen_dc, width, 1)
    previous = gdi32.SelectObject(memory_dc, bitmap)
    buffer = (ctypes.c_ubyte * (width * 4))()
    info = BitmapInfo()
    info.bmiHeader.biSize = ctypes.sizeof(BitmapInfoHeader)
    info.bmiHeader.biWidth = width
    info.bmiHeader.biHeight = -1
    info.bmiHeader.biPlanes = 1
    info.bmiHeader.biBitCount = 32
    try:
        if not gdi32.BitBlt(memory_dc, 0, 0, width, 1, screen_dc, left, top, 0x00CC0020):
            return []
        if not gdi32.GetDIBits(memory_dc, bitmap, 0, 1, buffer, ctypes.byref(info), 0):
            return []
        return [(buffer[offset + 2], buffer[offset + 1], buffer[offset]) for offset in range(0, width * 4, 4)]
    finally:
        gdi32.SelectObject(memory_dc, previous)
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(memory_dc)
        user32.ReleaseDC(0, screen_dc)


def _scene_tab_nudge_points(wrapper) -> tuple[tuple[int, int], tuple[int, int]] | None:
    rectangle = wrapper.rectangle()
    left = max(0, int(rectangle.left))
    width = max(1, min(int(rectangle.width() * 0.72), int(rectangle.right) - left))
    row_y = max(0, int(rectangle.top + 111))
    span = _active_tab_span(_capture_screen_row(left, row_y, width))
    if span is None:
        return None
    active_left, active_right = left + span[0], left + span[1]
    active_point = ((active_left + active_right) // 2, row_y)
    if active_left - left > 120:
        alternate_point = (active_left - 80, row_y)
    else:
        alternate_point = (min(left + width - 20, active_right + 80), row_y)
    return alternate_point, active_point


def _queued_requests() -> list[Path]:
    try:
        requests = RuntimePaths.discover().requests
    except RuntimeError:  # neither USERPROFILE nor LOCALAPPDATA is set
        return []
    return sorted(requests.glob("*.json"))


def _has_unclaimed_requests() -> bool:
    return bool(_queued_requests())


def _queued_request_scene_ids() -> set[str]:
    result: set[str] = set()
    for path in _queued_requests():
        with suppress(OSError, ValueError, TypeError):
            scene_id = json.loads(path.read_text(encoding="utf-8")).get("scene_id")
            if scene_id:
                result.add(str(scene_id))
    return result


def _scene_id_from_window_title(title: str) -> str | None:
    suffix = " - Cascadeur"
    if not title.endswith(suffix):
        return None
    path_or_name = title[: -len(suffix)]
    return hashlib.sha256(path_or_name.encode("utf-8")).hexdigest()[:24] if path_or_name else None


def _should_cycle_tab(target_scene_ids: set[str], active_scene_id: str | None) -> bool:
    """Whether the fallback trigger has to change scene tabs to reach the queued request.

    Requests bound to one scene are only claimed while that scene is in front,
    so another tab has to be cycled to. When the target is already in front the
    request is merely waiting for a busy UI thread (autosave, a long handler):
    cycling then walks away from the scene the caller is working in and leaves
    a different tab active afterwards, so later unbound reads hit the wrong scene.
    """
    return len(target_scene_ids) == 1 and next(iter(target_scene_ids)) != active_scene_id


def invoke_process_pending() -> TriggerEvidence:
    """Invoke Commands > Cascadeur Complete > Process Pending through UI Automation."""
    try:
        from pywinauto import Desktop
    except ImportError as exc:  # pragma: no cover - dependency check
        raise UIAutomationError("pywinauto is not installed") from exc

    global _CASCADEUR_HANDLE, _PROCESS_PENDING_POINTS
    desktop = Desktop(backend="uia")
    native_desktop = Desktop(backend="win32")
    wrapper = None
    if _CASCADEUR_HANDLE is not None:
        cached = native_desktop.window(handle=_CASCADEUR_HANDLE)
        if cached.exists(timeout=0.1, retry_interval=0.05):
            with suppress(Exception):
                wrapper = cached.wrapper_object()
    if wrapper is None:
        candidates = []
        for handle in _native_cascadeur_handles():
            with suppress(Exception):
                candidates.append(native_desktop.window(handle=handle).wrapper_object())
        if not candidates:
            raise UIAutomationError("No visible Cascadeur window", not_running=True)
        wrapper = max(candidates, key=lambda item: item.rectangle().width() * item.rectangle().height())
        _CASCADEUR_HANDLE = int(wrapper.handle)
        if _PROCESS_PENDING_POINTS and _PROCESS_PENDING_POINTS[0] != _CASCADEUR_HANDLE:
            _PROCESS_PENDING_POINTS = None
    window_spec = desktop.window(handle=wrapper.handle)
    process_pending_id = "Commands.Cascadeur Complete.Process Pending"

    def activate_foreground():
        """Make physical menu clicks safe in the presence of overlapping windows."""
        import ctypes

        user32 = ctypes.windll.user32
        handle = int(wrapper.handle)
        for _attempt in range(3):
            user32.ShowWindow(handle, 9)  # SW_RESTORE
            user32.BringWindowToTop(handle)
            user32.SetForegroundWindow(handle)
            # Windows reports the foreground handle before the compositor and
            # Qt input routing have fully settled. A short stabilization delay
            # prevents the subsequent physical menu click from landing on the
            # previously focused Codex window.
            time.sleep(0.5)
            if int(user32.GetForegroundWindow()) == handle:
                return
        _raise_if_feature_gate("the previous request")
        raise UIAutomationError("Cascadeur could not become the foreground window")

    def native_click(point: tuple[int, int]) -> None:
        """Send a physical click that Cascadeur's QML menu reliably accepts."""
        import ctypes

        user32 = ctypes.windll.user32
        user32.SetCursorPos(*point)
        time.sleep(0.15)
        user32.mouse_event(0x0002, 0, 0, 0, 0)  # MOUSEEVENTF_LEFTDOWN
        time.sleep(0.1)
        user32.mouse_event(0x0004, 0, 0, 0, 0)  # MOUSEEVENTF_LEFTUP

    activate_foreground()

    def center(item):
        rectangle = item.rectangle()
        return (
            int((rectangle.left + rectangle.right) / 2),
            int((rectangle.top + rectangle.bottom) / 2),
        )

    def exact_visible(spec, identity: str, timeout: float):
        if not spec.exists(timeout=timeout, retry_interval=0.05):
            raise UIAutomationError(f"Menu item did not appear: {identity}")
        item = spec.wrapper_object()
        if not item.is_visible():
            raise UIAutomationError(f"Menu item is not visible: {identity}")
        return item

    try:
        # Popup descendants in Cascadeur 2026.1's QML accessibility provider
        # can block UIA indefinitely. The stable MenuBar headings remain safe
        # to query. From the verified Commands heading, use version-pinned,
        # DPI-scaled popup offsets and let the bridge response provide the
        # definitive postcondition that Process Pending actually ran.
        if _PROCESS_PENDING_POINTS and _PROCESS_PENDING_POINTS[0] == int(wrapper.handle):
            _, neutral_point, commands_point, group_point, pending_point = _PROCESS_PENDING_POINTS
        else:
            commands = exact_visible(window_spec.child_window(title="Commands"), "Commands", 1.5)
            window_rect = wrapper.rectangle()
            # Maximized Qt windows report an eight-pixel negative resize
            # border.  Eighteen pixels from that rectangle maps to screen y=10,
            # a stable title-bar point; y=2 is still in the non-client border
            # and intermittently failed to dismiss the previous popup.
            neutral_point = (int((window_rect.left + window_rect.right) / 2), int(window_rect.top + 18))
            commands_point = center(commands)
            commands_rect = commands.rectangle()
            scale = max(0.5, commands_rect.height() / 28.0)
            popup_y = int(commands_rect.bottom + (55 * scale))
            group_point = (int(commands_rect.left + (112 * scale)), popup_y)
            pending_point = (int(group_point[0] + (181 * scale)), popup_y)
            _PROCESS_PENDING_POINTS = (
                int(wrapper.handle),
                neutral_point,
                commands_point,
                group_point,
                pending_point,
            )
        event_nudged = False
        target_scene_ids = _queued_request_scene_ids()
        active_scene_id = _scene_id_from_window_title(_native_window_title(int(wrapper.handle)))
        if _should_cycle_tab(target_scene_ids, active_scene_id):
            # Cycle exactly one tab with a native Ctrl+Tab chord. The
            # scene_activated bridge handler claims only requests matching the
            # newly active scene; repeated idempotent dispatches walk all open
            # tabs without ever executing on the wrong document. Cycling even
            # when the target is currently visible avoids relying on the QML
            # submenu for normal scene-bound traffic.
            import ctypes

            user32 = ctypes.windll.user32
            user32.keybd_event(0x11, 0, 0, 0)  # VK_CONTROL down
            user32.keybd_event(0x09, 0, 0, 0)  # VK_TAB down
            user32.keybd_event(0x09, 0, 0x0002, 0)  # VK_TAB up
            user32.keybd_event(0x11, 0, 0x0002, 0)  # VK_CONTROL up
            time.sleep(1.0)
            event_nudged = True
            if not _has_unclaimed_requests():
                return TriggerEvidence(
                    window_title=_native_window_title(int(wrapper.handle)),
                    menu_path=("Events", "scene_activated", "Cascadeur Complete"),
                    automation_id="Events.scene_activated.queue_drain",
                    invoked_at=time.time(),
                )
            # The command-menu drain applies the same scene-ID filter as the
            # event handler. It is therefore safe to fall through on a single
            # tab (where Ctrl+Tab emits no event) and harmless on a non-target
            # tab (where it leaves the request unclaimed for the next retry).
        if event_nudged and not _has_unclaimed_requests():
            return TriggerEvidence(
                window_title=_native_window_title(int(wrapper.handle)),
                menu_path=("Events", "scene_activated", "Cascadeur Complete"),
                automation_id="Events.scene_activated.queue_drain",
                invoked_at=time.time(),
            )
        # A title-bar click closes any stale QML popup without changing scene
        # selection or canceling an owned modal. Commands can then be opened
        # with one deterministic click instead of toggling an existing popup.
        native_click(neutral_point)
        time.sleep(0.4)
        native_click(commands_point)
        time.sleep(0.8)
        # Cascadeur 2026.1's QML submenu opens on hover. Clicking the group
        # closes the Commands popup and can route the next click to whichever
        # item occupies the same screen point (Poppet on some installations).
        import ctypes

        ctypes.windll.user32.SetCursorPos(*group_point)
        # The submenu animation and Qt input routing can take several frames
        # after the pointer enters the group.  A shorter delay intermittently
        # clicked the viewport before Process Pending became hit-testable.
        time.sleep(2.0)
        native_click(pending_point)
        time.sleep(0.15)
        automation_id = (
            "Events.scene_activated+" + process_pending_id if event_nudged else process_pending_id
        )
    except Exception as exc:
        raise UIAutomationError(f"Cascadeur command menu is unavailable: {exc}") from exc
    return TriggerEvidence(
        window_title=_native_window_title(int(wrapper.handle)),
        menu_path=("Commands", "Cascadeur Complete", "Process Pending"),
        automation_id=automation_id,
        invoked_at=time.time(),
    )


def resolve_autophysics_snap_warning(
    *, turn_off_single_use_features: bool = True, frames: str = "keys", appear_timeout: float = 15.0
) -> ModalEvidence:
    """Answer the dialogs Cascadeur shows for Snap to AutoPhysics.

    2026.2 first asks which frames receive the result (``Apply AutoPhysics``:
    ``All Frames`` / ``Only keys``). Both versions may then show the
    single-use-feature warning. A dialog is accepted only when it is an owned
    window with that exact title and both exact buttons, so an unrelated
    warning is never treated as an AutoPhysics confirmation.

    The first dialog appears after the action returns, seconds later in a heavy
    scene, so it is awaited for ``appear_timeout``. Giving up earlier leaves it
    open and blocks every following request.
    """
    try:
        from pywinauto import Desktop
    except ImportError as exc:  # pragma: no cover - dependency check
        raise UIAutomationError("pywinauto is not installed") from exc

    handles = _native_cascadeur_handles()
    if not handles:
        raise UIAutomationError("No visible Cascadeur window", not_running=True)
    desktop = Desktop(backend="uia")
    wrapper = max(
        (desktop.window(handle=handle).wrapper_object() for handle in handles),
        key=lambda item: item.rectangle().width() * item.rectangle().height(),
    )
    main = desktop.window(handle=wrapper.handle)
    answered = None
    question = main.child_window(title="Apply AutoPhysics", control_type="Window")
    warning = main.child_window(title="Warning", control_type="Window")
    deadline = time.monotonic() + appear_timeout
    while not (asked := question.exists(timeout=0.5, retry_interval=0.05)):
        if warning.exists(timeout=0.5, retry_interval=0.05) or time.monotonic() >= deadline:
            break
    if asked:
        choices = {
            "all": question.child_window(title="All Frames", control_type="Button"),
            "keys": question.child_window(title="Only keys", control_type="Button"),
        }
        if not all(item.exists(timeout=0.5, retry_interval=0.05) for item in choices.values()):
            raise UIAutomationError("Apply AutoPhysics dialog did not expose exact All Frames/Only keys buttons")
        _press(choices[frames])
        if question.exists(timeout=2.0, retry_interval=0.05):
            raise UIAutomationError("Apply AutoPhysics dialog did not close after the choice")
        answered = ModalEvidence(
            window_title="Apply AutoPhysics",
            button="All Frames" if frames == "all" else "Only keys",
            dismissed_at=time.time(),
        )
    if not warning.exists(timeout=1.5, retry_interval=0.05):
        if answered is not None:
            return answered
        raise UIAutomationError("Expected AutoPhysics confirmation dialog is not visible")
    yes = warning.child_window(title="Yes", control_type="Button")
    no = warning.child_window(title="No", control_type="Button")
    if not yes.exists(timeout=0.5, retry_interval=0.05) or not no.exists(timeout=0.5, retry_interval=0.05):
        raise UIAutomationError("AutoPhysics Warning dialog did not expose exact Yes/No buttons")
    button_name = "Yes" if turn_off_single_use_features else "No"
    _press(yes if turn_off_single_use_features else no)
    if warning.exists(timeout=2.0, retry_interval=0.05):
        raise UIAutomationError("AutoPhysics Warning dialog did not close after confirmation")
    return ModalEvidence(window_title="Warning", button=button_name, dismissed_at=time.time())


# Options windows that 2026.2 renamed. The catalog keeps the 2026.1 title; a flow
# accepts exactly that title or its 2026.2 successor.
RENAMED_WINDOWS = {
    "Glb/Gltf Export": "Export Glb/Gltf",
    "Glb/Gltf/Vrm(a) Import": "Import Glb/Gltf/Vrm(a)",
}


def _window_titles(title: str) -> tuple[str, ...]:
    return (title, RENAMED_WINDOWS[title]) if title in RENAMED_WINDOWS else (title,)


def complete_file_dialog(
    *,
    action_id: str,
    path: str,
    expected_dialog_title: str,
    options_title: str | None = None,
    options_accept_title: str | None = None,
    file_type_extension: str | None = None,
    timeout: float = 20.0,
    options_accept_index: int = 0,
    after_accept_title: str | None = None,
) -> FileDialogEvidence:
    """Complete one version-pinned Cascadeur 2026.1 file flow.

    Cascadeur exposes native Windows file dialogs as owned UIA ``Window``
    controls.  We accept only the exact expected title and the standard
    filename/accept automation IDs.  Optional QML import/export settings are
    also matched by exact title and button text before the native dialog is
    touched.
    """
    try:
        from pywinauto import Desktop
    except ImportError as exc:  # pragma: no cover - dependency check
        raise UIAutomationError("pywinauto is not installed") from exc

    handles = _native_cascadeur_handles()
    if not handles:
        raise UIAutomationError("No visible Cascadeur window", not_running=True)
    desktop = Desktop(backend="uia")
    owner = max(
        (desktop.window(handle=handle).wrapper_object() for handle in handles),
        key=lambda item: item.rectangle().width() * item.rectangle().height(),
    )
    owner_spec = desktop.window(handle=owner.handle)
    deadline = time.monotonic() + max(1.0, timeout)

    def remaining() -> float:
        return max(0.05, deadline - time.monotonic())

    if options_title:
        titles = _window_titles(options_title)
        options = owner_spec.child_window(
            title_re="(?:" + "|".join(re.escape(item) for item in titles) + ")$", control_type="Window"
        )
        if not options.exists(timeout=remaining(), retry_interval=0.05):
            _raise_if_feature_gate(action_id)
            raise UIAutomationError(f"Expected Cascadeur options window did not appear: {options_title}")
        if options.window_text() not in titles:
            raise UIAutomationError(f"Unexpected Cascadeur options window: {options.window_text()}")
        if not options_accept_title:
            raise UIAutomationError("options_accept_title is required for an options window")
        # Some windows repeat a button caption ("Choose..." per input row);
        # the registered flow names which occurrence to press.
        accept_options = options.child_window(
            title=options_accept_title, control_type="Button", found_index=int(options_accept_index)
        )
        if not accept_options.exists(timeout=min(2.0, remaining()), retry_interval=0.05):
            raise UIAutomationError(f"Expected options button did not appear: {options_title} > {options_accept_title}")
        _press(accept_options)

    # A trailing "*" pins a title prefix: some 2026.1 dialogs append the scene
    # name ("Save Scene <name>"). Everything before it must still match exactly.
    prefix = expected_dialog_title[:-1] if expected_dialog_title.endswith("*") else None
    # When Cascadeur's own window and the native file dialog share a title
    # ("Load video"), only the native common dialog (#32770) is the target.
    native = {"class_name": "#32770"} if options_title and options_title == expected_dialog_title else {}
    dialog = (
        owner_spec.child_window(title_re=re.escape(prefix) + ".*", control_type="Window", **native)
        if prefix is not None
        else owner_spec.child_window(title=expected_dialog_title, control_type="Window", **native)
    )
    if not dialog.exists(timeout=remaining(), retry_interval=0.05):
        _raise_if_feature_gate(action_id)
        raise UIAutomationError(
            f"Expected file dialog did not appear: {expected_dialog_title}; "
            f"owned windows: {owned_window_titles()}"
        )
    observed_title = dialog.window_text()
    if (prefix is None and observed_title != expected_dialog_title) or (
        prefix is not None and not observed_title.startswith(prefix)
    ):
        raise UIAutomationError(f"Unexpected file dialog: {dialog.window_text()}")
    dialog_wrapper = dialog.wrapper_object()
    dialog_rectangle = dialog_wrapper.rectangle()

    def descendant(*, automation_id: str, control_type: str):
        # Native common-dialog controls are separate HWND descendants.  On Qt
        # 6.8, pywinauto can resolve the owned dialog wrapper while returning
        # no children from that wrapper. Search the verified Cascadeur owner
        # tree and then constrain candidates to the exact dialog rectangle.
        matches = [
            item
            for item in owner.descendants(control_type=control_type)
            if (item.element_info.automation_id == automation_id or str(item.control_id()) == automation_id)
            and item.is_visible()
            and item.rectangle().left >= dialog_rectangle.left
            and item.rectangle().right <= dialog_rectangle.right
            and item.rectangle().top >= dialog_rectangle.top
            and item.rectangle().bottom <= dialog_rectangle.bottom
        ]
        if len(matches) != 1:
            return None
        return matches[0]

    filename_candidates = [
        item
        for item in owner.descendants(control_type="Edit")
        if item.element_info.automation_id in {"1001", "1148"}
        and item.is_visible()
        and item.rectangle().left >= dialog_rectangle.left
        and item.rectangle().right <= dialog_rectangle.right
        and item.rectangle().top >= dialog_rectangle.top
        and item.rectangle().bottom <= dialog_rectangle.bottom
    ]
    filename = filename_candidates[0] if len(filename_candidates) == 1 else None
    cancel = descendant(automation_id="2", control_type="Button")
    if filename is None:
        observed = [
            (
                item.element_info.control_type,
                item.element_info.automation_id,
                item.window_text(),
            )
            for item in owner.descendants()
            if item.is_visible()
            and item.rectangle().left >= dialog_rectangle.left
            and item.rectangle().right <= dialog_rectangle.right
            and item.rectangle().top >= dialog_rectangle.top
            and item.rectangle().bottom <= dialog_rectangle.bottom
        ]
        raise UIAutomationError(f"File dialog does not expose one filename Edit ID 1001/1148; observed={observed[:40]}")
    if cancel is None:
        raise UIAutomationError("File dialog does not expose cancel Button ID 2")
    selected_file_type = None
    if file_type_extension:
        extension = file_type_extension.casefold()
        extension_pattern = f"(*{extension})"
        file_type_candidates = [
            item
            for item in owner.descendants(control_type="ComboBox")
            if item.element_info.automation_id in {"1136", "FileTypeControlHost"}
            and item.is_visible()
            and item.rectangle().left >= dialog_rectangle.left
            and item.rectangle().right <= dialog_rectangle.right
            and item.rectangle().top >= dialog_rectangle.top
            and item.rectangle().bottom <= dialog_rectangle.bottom
        ]
        file_type = file_type_candidates[0] if len(file_type_candidates) == 1 else None
        if file_type is None:
            raise UIAutomationError("File dialog does not expose one file type ComboBox ID 1136/FileTypeControlHost")
        selected = str(file_type.selected_text() or "")
        if extension_pattern in selected.casefold():
            selected_file_type = selected
        else:
            file_type.expand()
            time.sleep(0.2)
            matches = [
                item
                for item in owner.descendants(control_type="ListItem")
                if item.is_visible() and extension_pattern in item.window_text().casefold()
            ]
            if len(matches) != 1:
                observed = [
                    item.window_text() for item in owner.descendants(control_type="ListItem") if item.is_visible()
                ]
                file_type.collapse()
                raise UIAutomationError(
                    f"File type {file_type_extension} did not match exactly one visible item: {observed}"
                )
            selected_file_type = matches[0].window_text()
            _press(matches[0])
    filename_automation_id = str(filename.element_info.automation_id or "1001")
    filename.set_edit_text(path)
    # The Windows 11 Open dialog publishes its ID 1 button only after a valid
    # existing filename has been entered. Resolve it after setting the path.
    accept = descendant(automation_id="1", control_type="Button")
    if accept is None:
        # Windows 11 may keep the Open button out of the UIA tree even after a
        # valid path is entered. The dialog title and owner are verified above,
        # so Enter in the filename field invokes its default action without
        # relying on localized button text.
        # Posting IDOK runs the same default action without keyboard focus;
        # Enter in the filename field stays the fallback.
        if not (_post_default_action(dialog) and not dialog.exists(timeout=2.0, retry_interval=0.05)):
            filename.type_keys("{ENTER}")
        accept_automation_id = "IDOK(default action)"
    else:
        _press(accept)
        accept_automation_id = "1"
    if dialog.exists(timeout=min(5.0, remaining()), retry_interval=0.05):
        raise UIAutomationError(f"File dialog did not close after accepting path: {expected_dialog_title}")
    if after_accept_title:
        if not options_title:
            raise UIAutomationError("after_accept_title requires an options window")
        finish = options.child_window(title=after_accept_title, control_type="Button")
        if not finish.exists(timeout=min(5.0, remaining()), retry_interval=0.05):
            raise UIAutomationError(f"Expected button did not appear: {options_title} > {after_accept_title}")
        _press(finish)
        if options.exists(timeout=min(10.0, remaining()), retry_interval=0.1):
            raise UIAutomationError(f"Options window did not close after {after_accept_title}: {options_title}")
    return FileDialogEvidence(
        action_id=action_id,
        options_title=options_title,
        dialog_title=expected_dialog_title,
        file_name_automation_id=filename_automation_id,
        accept_automation_id=accept_automation_id,
        file_type=selected_file_type,
        completed_at=time.time(),
    )


def _owner_spec():
    from pywinauto import Desktop

    handles = _native_cascadeur_handles()
    if not handles:
        return None
    desktop = Desktop(backend="uia")
    owner = max(
        (desktop.window(handle=handle).wrapper_object() for handle in handles),
        key=lambda item: item.rectangle().width() * item.rectangle().height(),
    )
    return desktop.window(handle=owner.handle)


EXPORT_VIDEO_TITLE = "Export video"
EXPORT_VIDEO_QUALITIES = ("LOW", "MEDIUM", "HIGH")


def complete_export_video_form(
    *,
    action_id: str,
    folder: str,
    name: str,
    width: int,
    height: int,
    quality: str = "LOW",
    timeout: float = 20.0,
) -> FileDialogEvidence:
    """Fill Cascadeur 2026.1's "Export video" window and start rendering.

    The window is Cascadeur's own form (no native file dialog): mode buttons,
    output folder and file name fields, width/height fields, quality buttons
    and "Start rendering". The observed layout is verified before anything is
    written; any mismatch aborts without starting a render.
    """
    if quality not in EXPORT_VIDEO_QUALITIES:
        raise UIAutomationError("quality must be LOW, MEDIUM or HIGH")
    spec = _owner_spec()
    if spec is None:
        raise UIAutomationError("No visible Cascadeur window", not_running=True)
    window_spec = spec.child_window(title=EXPORT_VIDEO_TITLE, control_type="Window")
    if not window_spec.exists(timeout=max(1.0, timeout), retry_interval=0.1):
        _raise_if_feature_gate(action_id)
        raise UIAutomationError(f"Expected window did not appear: {EXPORT_VIDEO_TITLE}; owned: {owned_window_titles()}")
    window = window_spec.wrapper_object()
    frame = window.rectangle()
    owner = spec.wrapper_object()

    def inside(item):
        r = item.rectangle()
        return item.is_visible() and frame.left <= r.left and r.right <= frame.right and frame.top <= r.top and (
            r.bottom <= frame.bottom
        )

    def button(title):
        matches = [
            item for item in owner.descendants(control_type="Button") if inside(item) and item.window_text() == title
        ]
        if len(matches) != 1:
            raise UIAutomationError(f"{EXPORT_VIDEO_TITLE} does not expose exactly one '{title}' button")
        return matches[0]

    edits = sorted(
        (item for item in owner.descendants(control_type="Edit") if inside(item)),
        key=lambda item: (item.rectangle().top, item.rectangle().left),
    )
    if len(edits) < 4:
        raise UIAutomationError(
            f"{EXPORT_VIDEO_TITLE} exposes {len(edits)} fields; expected folder, name, width and height"
        )
    folder_edit, name_edit, width_edit, height_edit = edits[:4]
    choose = button("Choose...")
    same_row = abs(folder_edit.rectangle().top - choose.rectangle().top) <= 4
    if not same_row or not width_edit.window_text().isdigit() or not height_edit.window_text().isdigit():
        raise UIAutomationError(f"{EXPORT_VIDEO_TITLE} layout differs from the verified 2026.1 form")
    _press(button("VIDEO FILE"))
    for edit, value in ((folder_edit, folder), (name_edit, name), (width_edit, str(width)), (height_edit, str(height))):
        edit.iface_value.SetValue(value)
        time.sleep(0.1)
        if edit.window_text() != value:
            raise UIAutomationError(f"{EXPORT_VIDEO_TITLE} field did not accept {value!r}: {edit.window_text()!r}")
    _press(button(quality))
    _press(button("Start rendering"))
    return FileDialogEvidence(
        action_id=action_id,
        options_title=None,
        dialog_title=EXPORT_VIDEO_TITLE,
        file_name_automation_id="form:name",
        accept_automation_id="Start rendering",
        file_type=None,
        completed_at=time.time(),
    )


def finish_export_video_form(timeout: float = 60.0) -> bool:
    """Close the "Export video" completion screen (its "Ok" button appears after rendering)."""
    spec = _owner_spec()
    if spec is None:
        raise UIAutomationError("No visible Cascadeur window", not_running=True)
    window = spec.child_window(title=EXPORT_VIDEO_TITLE, control_type="Window")
    if not window.exists(timeout=0.5, retry_interval=0.1):
        return False
    done = window.child_window(title="Ok", control_type="Button")
    if not done.exists(timeout=max(1.0, timeout), retry_interval=0.2):
        raise UIAutomationError(f"{EXPORT_VIDEO_TITLE} did not reach its completion screen")
    _press(done)
    if window.exists(timeout=5.0, retry_interval=0.1):
        raise UIAutomationError(f"{EXPORT_VIDEO_TITLE} did not close after Ok")
    return True


FEATURE_GATE_TITLE = "Feature not available"


def dismiss_feature_gate() -> str | None:
    """Close Cascadeur's license gate ("Feature not available": Upgrade/Sync/Close).

    Returns the gate's text when one was open. Only "Close" is pressed; Upgrade
    and Sync are account actions left to the user.
    """
    try:
        spec = _owner_spec()
        if spec is None:
            return None
        gate = spec.child_window(title=FEATURE_GATE_TITLE, control_type="Window")
        if not gate.exists(timeout=0.2, retry_interval=0.05):
            return None
        wrapper = gate.wrapper_object()
        texts = [item.window_text() for item in wrapper.descendants() if item.window_text()]
        detail = " / ".join(text for text in texts if text not in ("Upgrade", "Sync", "Close"))[:300]
        _press(gate.child_window(title="Close", control_type="Button"))
        gate.wait_not("exists", timeout=5, retry_interval=0.1)
        return detail or FEATURE_GATE_TITLE
    except Exception:  # pragma: no cover - diagnostics must not mask the caller's error
        return None


def _raise_if_feature_gate(context: str) -> None:
    detail = dismiss_feature_gate()
    if detail is not None:
        raise UIAutomationError(
            f"Cascadeur reported '{FEATURE_GATE_TITLE}' for {context} (license does not include it): {detail}",
            license_gated=True,
        )


def owned_window_titles() -> list[str]:
    """List the titles of windows owned by the main Cascadeur window (dialogs, modals)."""
    try:
        spec = _owner_spec()
        if spec is None:
            return []
        return [item.window_text() for item in spec.wrapper_object().children(control_type="Window")]
    except Exception:  # pragma: no cover - diagnostics only
        return []


def cancel_owned_file_dialogs() -> list[str]:
    """Cancel every owned native file dialog (identified by its Cancel button ID 2)."""
    canceled: list[str] = []
    try:
        spec = _owner_spec()
        if spec is None:
            return canceled
        for window in spec.wrapper_object().children(control_type="Window"):
            buttons = [
                item for item in window.descendants(control_type="Button") if item.element_info.automation_id == "2"
            ]
            if len(buttons) == 1:
                _press(buttons[0])
                canceled.append(window.window_text())
    except Exception:  # pragma: no cover - best effort recovery
        pass
    return canceled


def cancel_file_flow(*, expected_dialog_title: str, options_title: str | None = None) -> bool:
    """Best-effort cancellation for an exact file flow after adapter failure."""
    try:
        from pywinauto import Desktop
    except ImportError:  # pragma: no cover - dependency check
        return False
    handles = _native_cascadeur_handles()
    if not handles:
        return False
    desktop = Desktop(backend="uia")
    owner = max(
        (desktop.window(handle=handle).wrapper_object() for handle in handles),
        key=lambda item: item.rectangle().width() * item.rectangle().height(),
    )
    owner_spec = desktop.window(handle=owner.handle)
    canceled = False
    for title in (expected_dialog_title, *_window_titles(options_title or "")):
        if not title:
            continue
        window = (
            owner_spec.child_window(title_re=re.escape(title[:-1]) + ".*", control_type="Window")
            if title.endswith("*")
            else owner_spec.child_window(title=title, control_type="Window")
        )
        if not window.exists(timeout=0.2, retry_interval=0.05):
            continue
        wrapper = window.wrapper_object()
        cancel = [item for item in wrapper.descendants(control_type="Button") if item.element_info.automation_id == "2"]
        if len(cancel) == 1:
            _press(cancel[0])
        else:
            wrapper.close()
        canceled = True
    return canceled


def resolve_optional_rig_mode_helper(*, enter_rig_mode: bool = False, timeout: float = 8.0) -> ModalEvidence | None:
    """Resolve the optional post-import Rig Mode Helper using exact buttons."""
    try:
        from pywinauto import Desktop
    except ImportError as exc:  # pragma: no cover - dependency check
        raise UIAutomationError("pywinauto is not installed") from exc
    handles = _native_cascadeur_handles()
    if not handles:
        raise UIAutomationError("No visible Cascadeur window", not_running=True)
    desktop = Desktop(backend="uia")
    owner = max(
        (desktop.window(handle=handle).wrapper_object() for handle in handles),
        key=lambda item: item.rectangle().width() * item.rectangle().height(),
    )
    deadline = time.monotonic() + max(0.1, timeout)
    helper = None
    while time.monotonic() < deadline:
        helper = next(
            (
                item
                for item in owner.descendants(control_type="Window")
                if item.is_visible() and item.window_text().strip().casefold() == "rig mode helper"
            ),
            None,
        )
        if helper is not None:
            break
        time.sleep(0.1)
    if helper is None:
        return None
    yes = [item for item in helper.descendants(control_type="Button") if item.window_text() == "Yes"]
    no = [item for item in helper.descendants(control_type="Button") if item.window_text() == "No"]
    if len(yes) != 1 or len(no) != 1:
        raise UIAutomationError("Rig Mode Helper did not expose exact Yes/No buttons")
    button_name = "Yes" if enter_rig_mode else "No"
    _press(yes[0] if enter_rig_mode else no[0])
    return ModalEvidence(window_title="Rig Mode Helper", button=button_name, dismissed_at=time.time())
