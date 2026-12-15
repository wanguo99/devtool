"""Restore the host environment for child processes."""
import os
import sys


def external_environment(environment=None):
    """Do not expose the bundled Python libraries to system commands.

    A one-file executable temporarily changes LD_LIBRARY_PATH for its runtime.
    Programs such as git, ssh and docker must use their own system libraries.
    An independent invocation of this executable gets its own extraction.
    """
    result = dict(os.environ if environment is None else environment)
    if getattr(sys, "frozen", False):
        original = result.pop("LD_LIBRARY_PATH_ORIG", None)
        if original is None:
            result.pop("LD_LIBRARY_PATH", None)
        else:
            result["LD_LIBRARY_PATH"] = original
        # Shells, Python scripts and other tools can later invoke a frozen
        # executable themselves. All independent launches
        # must start outside this bootloader's private application state.
        for key in tuple(result):
            if key.startswith("_PYI_"):
                del result[key]
        result["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return result
