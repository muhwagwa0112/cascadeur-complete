import importlib.util
import sys
from pathlib import Path

import pytest


def test_bridge_handler_registry_has_scene_and_layer_routes():
    path = Path(__file__).parents[1] / "cascadeur_side" / "cascadeur_complete" / "handler_registry.py"
    spec = importlib.util.spec_from_file_location("cascadeur_complete_bridge_registry", path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)

    @module.handler("example.read")
    def example(_scene, _arguments, _request, _context):
        return {"ok": True}, []

    handled, result = module.dispatch("example.read", None, {}, {}, {})
    assert handled is True
    assert result == ({"ok": True}, [])
    assert module.registered_operations() == ("example.read",)


def test_bridge_handler_modules_register_structured_routes():
    root = Path(__file__).parents[1] / "cascadeur_side" / "cascadeur_complete" / "handlers"
    sources = "\n".join(path.read_text(encoding="utf-8") for path in root.glob("*.py"))
    for route in (
        "scene.list",
        "io.import_dae",
        "io.export_dae",
        "io.import_audio",
        "scene.validate",
        "layer.folder",
        "object.hierarchy",
        "object.properties",
        "object.behaviors",
        "object.create",
        "object.parent",
        "object.unparent",
        "render.viewport_capture",
        "render.camera_create",
        "render.camera_aim",
        "render.light_point",
        "render.light_spot",
        "render.image",
        "physics.auto_state",
        "physics.auto_enable",
        "physics.auto_snap",
        "physics.state",
        "physics.center_of_mass",
        "physics.ballistic",
        "physics.collision_create",
        "physics.collision_delete",
        "physics.constraint_point",
        "physics.constraint_transform",
        "rig.state",
        "rig.constraint_drivers",
        "rig.mass_set",
        "rig.joint_create",
        "rig.rig_info_create",
        "rig.ik_chain_create",
        "rig.rig_elements_create",
        "rig.additional_point_create",
        "rig.additional_box_create",
        "rig.spline_ik_create",
        "rig.twist",
        "generation.state",
        "generation.inbetweening",
        "generation.root_motion",
        "generation.unbaking",
        "animation.key_reduce",
        "animation.cycle_query",
        "editing.mirror",
        "timeline.range",
        "generation.auto_posing",
        "system.logs",
        "system.view_mode",
    ):
        assert f'"{route}"' in sources


def test_focus_and_open_events_drain_complete_queue():
    root = Path(__file__).parents[1] / "cascadeur_side" / "cascadeur_complete_events"
    for relative in ("scene_activated/drain.py", "scene_opened/drain.py"):
        source = (root / relative).read_text(encoding="utf-8")
        assert "cascadeur_complete.runtime import process_pending" in source
        assert "process_pending(scene, matching_scene_only=True)" in source


def test_entry_points_install_the_ui_thread_pump():
    bridge = Path(__file__).parents[1] / "cascadeur_side"
    sources = [
        bridge / "cascadeur_complete" / "__init__.py",
        bridge / "cascadeur_complete" / "process_pending.py",
        bridge / "cascadeur_complete_events" / "scene_activated" / "drain.py",
        bridge / "cascadeur_complete_events" / "scene_opened" / "drain.py",
    ]
    for path in sources:
        assert "ensure_installed()" in path.read_text(encoding="utf-8"), path


def test_pump_never_installs_outside_cascadeur():
    import importlib.util
    import sys
    import types

    path = Path(__file__).parents[1] / "cascadeur_side" / "cascadeur_complete" / "pump.py"
    spec = importlib.util.spec_from_file_location("cascadeur_complete_pump_probe", path)
    module = importlib.util.module_from_spec(spec)
    previous = sys.modules.get("csc")
    sys.modules.setdefault("csc", types.ModuleType("csc"))
    try:
        spec.loader.exec_module(module)
        assert module.ensure_installed() is False
        assert module.status()["hwnd"] is None
    finally:
        if previous is None:
            sys.modules.pop("csc", None)


def test_pump_hot_reloads_changed_handler_modules(tmp_path):
    import importlib
    import importlib.util
    import shutil
    import sys
    import time
    import types

    source = Path(__file__).parents[1] / "cascadeur_side" / "cascadeur_complete"
    package_root = tmp_path / "hotreload_bridge"
    shutil.copytree(source, package_root, ignore=shutil.ignore_patterns("__pycache__"))
    name = "hotreload_bridge"
    previous_csc = sys.modules.get("csc")
    sys.modules["csc"] = types.ModuleType("csc")
    spec = importlib.util.spec_from_file_location(
        name, package_root / "__init__.py", submodule_search_locations=[str(package_root)]
    )
    package = importlib.util.module_from_spec(spec)
    sys.modules[name] = package
    try:
        spec.loader.exec_module(package)
        importlib.import_module(name + ".runtime")
        pump = importlib.import_module(name + ".pump")
        registry = importlib.import_module(name + ".handler_registry")
        before = set(registry.registered_operations())
        assert "test.hot_reloaded" not in before
        pump._reload_handlers_if_changed()  # records the baseline stamp

        system = package_root / "handlers" / "system.py"
        system.write_text(
            system.read_text(encoding="utf-8")
            + '\n\n@handler("test.hot_reloaded")\ndef _hot_reloaded(scene, arguments, request, context):\n'
            + "    return {}, []\n",
            encoding="utf-8",
        )
        time.sleep(0.01)
        pump._reload_handlers_if_changed()

        assert "test.hot_reloaded" in registry.registered_operations()
        assert before < set(registry.registered_operations())
        assert pump.status()["processed"] == 0
        assert pump._state["handlers_reloaded"] == 1
    finally:
        for module in [item for item in sys.modules if item == name or item.startswith(name + ".")]:
            del sys.modules[module]
        if previous_csc is None:
            sys.modules.pop("csc", None)
        else:
            sys.modules["csc"] = previous_csc


def test_installed_command_finds_moved_modules_and_keeps_real_import_errors(tmp_path, monkeypatch):
    path = Path(__file__).parents[1] / "cascadeur_side" / "cascadeur_complete" / "handler_registry.py"
    spec = importlib.util.spec_from_file_location("cascadeur_complete_bridge_registry_moved", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for package in ("commands", "scripts", "scripts/collision"):
        (tmp_path / package).mkdir()
        (tmp_path / package / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "scripts/collision/add_box.py").write_text("moved = True\n", encoding="utf-8")
    (tmp_path / "scripts/collision/broken.py").write_text("import missing_dependency_xyz\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    for name in ("commands", "scripts", "scripts.collision"):
        monkeypatch.delitem(sys.modules, name, raising=False)

    assert module.installed_command("collision.add_box").__name__ == "scripts.collision.add_box"
    with pytest.raises(ModuleNotFoundError, match="missing_dependency_xyz"):
        module.installed_command("collision.broken")
    with pytest.raises(RuntimeError, match="no command module"):
        module.installed_command("collision.absent")


def _bridge_registry():
    path = Path(__file__).parents[1] / "cascadeur_side" / "cascadeur_complete" / "handler_registry.py"
    spec = importlib.util.spec_from_file_location("cascadeur_complete_bridge_registry_layers", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cycles_are_read_as_copies_and_only_once():
    class Cycle:
        def __init__(self, first, last):
            self.first_active_frame_index, self.last_active_frame_index = first, last

    class Viewer:
        def __init__(self, layer):
            self.layer = layer

        def find_cycle(self, frame):
            return next((Cycle(*item) for item in self.layer if item[0] <= frame <= item[1]), None)

        def get_cycles_in_frames(self, first, last):  # hands out objects the layer still owns
            raise AssertionError("reading cycles this way corrupts the layer")

    csc = type("csc", (), {"layers": type("layers", (), {"CyclesViewer": Viewer})})
    cycles = _bridge_registry().iter_cycles(csc, [(2, 15), (20, 24)], 0, 30)

    assert [(item.first_active_frame_index, item.last_active_frame_index) for item in cycles] == [(2, 15), (20, 24)]


class _Id(str):
    def is_null(self):
        return self == ""


class _Timeline:
    """root > character > (arm > hand, elbow), head: linked folders select as a group."""

    parents = {"character": "root", "arm": "character", "hand": "arm", "elbow": "arm", "head": "character", "root": ""}
    tracks = ("hand", "elbow", "head")

    def __init__(self):
        self.linked = {"root", "character", "arm"}
        self.selected = set()

    def under(self, folder):
        found = {item for item, parent in self.parents.items() if parent == folder}
        return {folder} | found.union(*(self.under(item) for item in found))

    # LayersViewer
    def all_layer_ids(self):
        return [_Id(item) for item in self.tracks]

    def header(self, item):
        return type("Header", (), {"parent": _Id(self.parents[item])})

    def has_item(self, item):
        return item in self.parents

    # Selector and session
    def selection(self):
        return self

    def item_ids(self):
        return list(self.selected)

    def set_uncheckable_folder_id(self, folder, uncheckable):
        (self.linked.discard if uncheckable else self.linked.add)(str(folder))

    def take_layers_selector(self):
        return self

    def set_full_selection_by_parts(self, items, _first, _last):
        self.selected = {str(item) for item in items}
        for item in list(self.selected):
            folder = self.parents[item]
            while folder:
                if folder in self.linked:
                    self.selected |= self.under(folder)
                folder = self.parents[folder]

    # DomainScene
    def layers_viewer(self):
        return self

    get_layers_selector = layers_viewer

    def modify_with_session(self, _name, function):
        function(None, None, None, self)
        return True


def test_a_single_track_is_selected_out_of_linked_folders_and_relinked():
    registry, timeline = _bridge_registry(), _Timeline()

    with registry.selected_layers(timeline, [_Id("hand")], 0, 10, str):
        assert timeline.selected & set(timeline.tracks) == {"hand"}
    assert timeline.linked == {"root", "character", "arm"}


def test_selecting_every_track_leaves_the_folders_linked():
    registry, timeline = _bridge_registry(), _Timeline()

    assert registry.select_layers(timeline, timeline.all_layer_ids(), 0, 10, str) == []
    assert set(timeline.tracks) <= timeline.selected
