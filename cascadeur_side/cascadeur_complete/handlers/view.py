"""View-state toggles that Cascadeur only exposes as registered UI actions.

These actions change what Cascadeur draws (silhouette, grids, ghosts,
trajectories, panels) without touching scene data, so the bridge cannot observe
them. The bridge dispatches exactly one whitelisted 2026.1 action id and the
host verifies the rendered window changed (``viewport_render_changed``).
"""

from __future__ import annotations

from ..handler_registry import handler, transact

VIEW_ACTIONS = {
    "view.silhouette": "View.Silhouette mode",
    "view.isometric_grid": "View.Isometric Grid",
    "view.composition": "View.Composition",
    "view.trajectory": "TrajectoryTool.Switch trajectory activity",
    "view.trajectory_translate": "TrajectoryTool.Translate mode",
    "view.trajectory_rotate": "TrajectoryTool.Rotate mode",
    "view.trajectory_direction": "TrajectoryTool.Direction mode",
    "view.trajectory_edit": "TrajectoryTool.Trajectory edit mode",
    "view.ballistic_ghosts": "BallisticTrajectoryTool.Switch ballistic ghosts",
    "view.fingers_drawing": "AutoPosingTool.SwitchFingersDrawing",
    "physics.autophysics_freeze": "AutoPhysicsTool.Switch Frozen Auto Physics",
}
GHOST_ACTIONS = {
    "keyframe": "GhostTool.Keyframe ghosts",
    "neighbor": "GhostTool.Neighbor frame ghosts",
    "next": "GhostTool.Next frames ghosts",
    "previous": "GhostTool.Previous frames ghosts",
    "selected": "GhostTool.Ghosts for selected frames",
    "disable": "GhostTool.Disable ghost",
}
TOOL_WINDOW_ACTIONS = {
    "view.control_picker": "Window.Control picker",
    "view.node_editor": "Window.Node editor",
}


def _dispatch(context, action_id):
    result = context["csc"].app.get_application().get_action_manager().call_action(action_id)
    return {"action_id": action_id, "return_value": context["json_safe"](result)}


def _select(scene, arguments, context):
    ids = [str(item) for item in arguments.get("ids", [])]
    if not ids:
        return []
    domain = context["domain_scene"](scene)
    existing = {context["id_string"](item) for item in domain.model_viewer().get_objects()}
    unknown = sorted(set(ids) - existing)
    if unknown:
        raise KeyError("Unknown object IDs: " + ", ".join(unknown))
    converted = [context["object_id"](item) for item in ids]

    def apply(_model, _update, _scene, session):
        session.take_selector().select(set(converted), converted[0])

    transact(domain.modify_with_session, "Cascadeur Complete: select for view toggle", apply)
    return ids


@handler(*VIEW_ACTIONS)
def view_toggle(scene, arguments, request, context):
    operation = str((request.get("operations") or [{}])[0].get("name", ""))
    if operation == "view.composition" and arguments.get("layout") is not None:
        # The host has pressed the layout's button; the action would hide the overlay again.
        return {"layout": str(arguments["layout"]), "execution": "Scene settings > Composition"}, []
    selected = _select(scene, arguments, context)
    return {**_dispatch(context, VIEW_ACTIONS[operation]), "selected_ids": selected}, []


@handler("view.ghost")
def ghost(scene, arguments, _request, context):
    mode = str(arguments.get("mode", "keyframe"))
    if mode not in GHOST_ACTIONS:
        raise ValueError("ghost mode must be one of: " + ", ".join(sorted(GHOST_ACTIONS)))
    selected = _select(scene, arguments, context)
    return {**_dispatch(context, GHOST_ACTIONS[mode]), "mode": mode, "selected_ids": selected}, []


@handler(*TOOL_WINDOW_ACTIONS)
def tool_window(_scene, arguments, request, context):
    # These actions toggle a window, so the host checks its state first and
    # verifies it afterwards. (csc.tools.ControlPicker.activate/deactivate are
    # Rig Mode hooks that carry picker profiles across, not a way to open it, and
    # "Window.Node editor turn on/off" opens nothing.)
    state = str(arguments.get("state", "on"))
    if state not in ("on", "off"):
        raise ValueError("state must be on or off")
    operation = str((request.get("operations") or [{}])[0].get("name", ""))
    return {**_dispatch(context, TOOL_WINDOW_ACTIONS[operation]), "state": state}, []


@handler("system.settings_read", "system.settings_set")
def settings_window(_scene, _arguments, _request, context):
    """Open the Settings window; the host reads and applies settings through it."""
    return _dispatch(context, "Window.Settings window"), []
