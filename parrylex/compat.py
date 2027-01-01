"""Compatibility helpers for importing the former Parrylex sections."""

import sys


def bind_runtime(module, runtime=None):
    """Expose the agent namespace in a section module without executing it."""
    if runtime is None:
        runtime = sys.modules.get("agent")
        if runtime is None:
            runtime = sys.modules.get("__main__")

    if runtime is None:
        return

    namespace = module.__dict__
    for name, value in vars(runtime).items():
        namespace[name] = value

