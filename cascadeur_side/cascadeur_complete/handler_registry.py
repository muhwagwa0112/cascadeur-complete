from __future__ import annotations

from contextlib import contextmanager

_HANDLERS = {}
_POSTCONDITIONS = {}


def handler(*operation_names, postconditions=()):
    """Register a bridge handler and the postconditions it asserts on success.

    ``postconditions`` is either a tuple applied to every operation name or a
    mapping from operation name to tuple.  A declared postcondition must be
    enforced by the handler itself (it raises ``AssertionError`` when the
    observed state differs), because the runtime reports every declared id as
    satisfied whenever the handler returns normally.  Handlers whose checks
    depend on arguments return ``observed_postconditions`` in their result
    instead, which replaces the static declaration for that call.
    """

    def register(function):
        for name in operation_names:
            if name in _HANDLERS:
                raise RuntimeError("Duplicate Cascadeur Complete handler: " + name)
            _HANDLERS[name] = function
            declared = postconditions.get(name, ()) if isinstance(postconditions, dict) else postconditions
            _POSTCONDITIONS[name] = tuple(declared)
        return function

    return register


def dispatch(operation_name, scene, arguments, request, context):
    function = _HANDLERS.get(operation_name)
    if function is None:
        return False, None
    return True, function(scene, arguments, request, context)


def declared_postconditions(operation_name):
    return _POSTCONDITIONS.get(operation_name, ())


def registered_operations():
    return tuple(sorted(_HANDLERS))


def installed_command(relative_name):
    """Import a Cascadeur command module from wherever this build keeps it.

    2026.2 moved the center-of-mass, collision, IK and animation helper commands
    from the ``commands`` package to ``scripts``; the modules kept their names.
    """
    import importlib

    for package in ("commands", "scripts"):
        name = package + "." + relative_name
        try:
            return importlib.import_module(name)
        except ModuleNotFoundError as exc:
            # Only a missing module moves on; a broken import inside it is an error.
            if not (name + ".").startswith(str(exc.name) + "."):
                raise
    raise RuntimeError("This Cascadeur build has no command module: " + relative_name)


def transact(method, name, func):
    """Run ``method(name, func)`` (a DomainScene ``modify*``) and surface failures.

    Cascadeur logs an exception raised inside a transaction and aborts it, but
    does not propagate it to the caller, so a failed edit looked like a silent
    no-op and surfaced later as a misleading postcondition. The exception is
    re-raised inside (keeping Cascadeur's abort) and raised again here.
    """
    errors = []

    def guarded(*args):
        try:
            return func(*args)
        except Exception as exc:
            errors.append(exc)
            raise

    result = method(name, guarded)
    if errors:
        raise errors[0]
    return result


def iter_cycles(csc, layer, first, last):
    """Yield each cycle of ``layer`` that touches frames ``first..last`` once.

    ``CyclesViewer.get_cycles_in_frames`` hands Python the cycles the layer still
    owns; once they are garbage collected the layer is corrupt, Cascadeur refuses
    to save ("checkCycles: no keys!") and soon crashes. ``find_cycle`` returns a
    copy, so walk the frames with it instead.
    """
    viewer = csc.layers.CyclesViewer(layer)
    seen = set()
    frame = first
    while frame <= last:
        cycle = viewer.find_cycle(frame)
        if cycle is not None:
            start, end = int(cycle.first_active_frame_index), int(cycle.last_active_frame_index)
            if (start, end) not in seen:
                seen.add((start, end))
                yield cycle
            frame = max(frame, end)
        frame += 1


def select_layers(domain, layer_ids, first, last, id_string, name="Cascadeur Complete: select interval"):
    """Select exactly ``layer_ids`` over an interval; return the folders it had to unlink.

    A timeline folder selects as a group by default, so picking one track of a
    character silently selected all of them and a menu action then edited tracks
    nobody asked for. Folders that widen the selection are made uncheckable,
    outermost first, until only the requested tracks remain. ``relink_folders``
    restores them; doing so widens the selection again.
    """
    viewer = domain.layers_viewer()
    tracks = {id_string(item) for item in viewer.all_layer_ids()}
    wanted = {id_string(item) for item in layer_ids}

    def select():
        def apply(_model, _update, _scene, session):
            session.take_layers_selector().set_full_selection_by_parts(list(layer_ids), first, last)

        transact(domain.modify_with_session, name, apply)
        return {id_string(item) for item in domain.get_layers_selector().selection().item_ids()} & tracks

    ancestors = []
    for layer_id in layer_ids:
        chain = []
        folder = viewer.header(layer_id).parent
        while not folder.is_null() and viewer.has_item(folder):
            chain.append(folder)
            folder = viewer.header(folder).parent
        for item in reversed(chain):
            if all(id_string(item) != id_string(known) for known in ancestors):
                ancestors.append(item)
    unlinked = []
    selected = select()
    for folder in ancestors:
        if selected == wanted:
            break
        domain.get_layers_selector().set_uncheckable_folder_id(folder, True)
        unlinked.append(folder)
        selected = select()
    if selected != wanted:
        relink_folders(domain, unlinked)
        raise AssertionError(
            f"POSTCONDITION_FAILED: {len(selected)} track(s) are selected instead of the {len(wanted)} requested"
        )
    return unlinked


@contextmanager
def selected_layers(domain, layer_ids, first, last, id_string):
    """Hold an exact track selection while a Timeline menu action runs."""
    unlinked = select_layers(domain, layer_ids, first, last, id_string)
    try:
        yield
    finally:
        relink_folders(domain, unlinked)


def relink_folders(domain, folders):
    """Make folders select as a group again after a temporary exact selection."""
    selector = domain.get_layers_selector()
    for folder in folders:
        selector.set_uncheckable_folder_id(folder, False)


def read_casc_data(path, member):
    """Return the ``Data`` of one JSON member of a saved scene.

    CASC files are ZIP archives with Zstandard members, which embedded Python
    cannot decode; Windows ships bsdtar, which can.
    """
    import json
    import os
    import subprocess

    completed = subprocess.run(
        ["tar", "-xOf", str(path), member],
        capture_output=True,
        check=False,
        timeout=10,
        creationflags=0x08000000 if os.name == "nt" else 0,
    )
    if completed.returncode != 0:
        raise RuntimeError("Unable to read " + member + " from the saved scene")
    return json.loads(completed.stdout.decode("utf-8"))["Data"]
