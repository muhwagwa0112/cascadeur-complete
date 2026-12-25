from __future__ import annotations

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
