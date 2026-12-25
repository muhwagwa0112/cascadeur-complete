from types import SimpleNamespace

import pytest

from cascadeur_complete import uia
from cascadeur_complete.uia import _is_cascadeur_window_title, _scene_id_from_window_title, _should_cycle_tab


def test_cascadeur_window_title_is_exact_and_does_not_match_codex_tasks():
    assert _is_cascadeur_window_title("Cascadeur")
    assert _is_cascadeur_window_title("C:/Scenes/walk.casc - Cascadeur")
    assert not _is_cascadeur_window_title("Implement Cascadeur MCP - Codex")
    assert not _is_cascadeur_window_title("Cascadeur Complete")


def test_window_title_maps_to_bridge_scene_identity():
    assert (
        _scene_id_from_window_title("C:/Program Files/Cascadeur/samples/Cube.casc - Cascadeur")
        == "fe0b06613aaf5156deda2b49"
    )
    assert _scene_id_from_window_title("Cascadeur") is None


def test_press_prefers_focus_free_patterns_over_a_physical_click():
    from cascadeur_complete.uia import _press

    calls = []

    class Invokable:
        def invoke(self):
            calls.append("invoke")

        def click_input(self):
            calls.append("click")

    class Selectable:
        def invoke(self):
            raise RuntimeError("no InvokePattern")

        def select(self):
            calls.append("select")

        def click_input(self):
            calls.append("click")

    class ClickOnly:
        def click_input(self):
            calls.append("click")

    assert _press(Invokable()) == "invoke"
    assert _press(Selectable()) == "select"
    assert _press(ClickOnly()) == "click"
    assert calls == ["invoke", "select", "click"]


def test_fallback_trigger_does_not_leave_the_scene_that_is_already_in_front():
    front = _scene_id_from_window_title("C:/work/dance.casc - Cascadeur")
    assert not _should_cycle_tab({front}, front)  # waiting on a busy UI thread, not on a tab change
    assert _should_cycle_tab({"another-scene"}, front)
    assert _should_cycle_tab({"another-scene"}, None)
    assert not _should_cycle_tab(set(), front)
    assert not _should_cycle_tab({"a", "b"}, front)


class _LateDialog:
    """A control that exists only from the nth poll on and disappears once pressed."""

    def __init__(self, appears_after=0, children=None):
        self.polls = 0
        self.appears_after = appears_after
        self.children = children or {}
        self.gone = False

    def exists(self, **_kwargs):
        self.polls += 1
        return not self.gone and self.polls > self.appears_after

    def child_window(self, title, control_type):
        return self.children[title]


def test_snap_confirmation_waits_for_a_dialog_that_appears_late(monkeypatch):
    import pywinauto

    keys, every = _LateDialog(), _LateDialog()
    question = _LateDialog(4, {"Only keys": keys, "All Frames": every})
    never = _LateDialog(10**9)
    main = SimpleNamespace(
        handle=1,
        rectangle=lambda: SimpleNamespace(width=lambda: 10, height=lambda: 10),
        child_window=lambda title, control_type: question if title == "Apply AutoPhysics" else never,
    )
    main.wrapper_object = lambda: main
    monkeypatch.setattr(pywinauto, "Desktop", lambda backend: SimpleNamespace(window=lambda handle: main))
    monkeypatch.setattr(uia, "_native_cascadeur_handles", lambda: [1])

    def press(control):
        assert control is keys
        question.gone = True

    monkeypatch.setattr(uia, "_press", press)
    assert uia.resolve_autophysics_snap_warning(frames="keys").button == "Only keys"


def test_snap_confirmation_gives_up_after_the_timeout(monkeypatch):
    import pywinauto

    never = _LateDialog(10**9)
    main = SimpleNamespace(
        handle=1,
        rectangle=lambda: SimpleNamespace(width=lambda: 10, height=lambda: 10),
        child_window=lambda title, control_type: never,
    )
    main.wrapper_object = lambda: main
    monkeypatch.setattr(pywinauto, "Desktop", lambda backend: SimpleNamespace(window=lambda handle: main))
    monkeypatch.setattr(uia, "_native_cascadeur_handles", lambda: [1])
    with pytest.raises(uia.UIAutomationError, match="not visible"):
        uia.resolve_autophysics_snap_warning(appear_timeout=0.0)
