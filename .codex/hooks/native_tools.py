"""Resolve native Windows executables without searching the editable checkout."""
import os
import shutil


def executable(name):
    if os.name != "nt":
        return name
    # Python 3.12+ may otherwise prepend the current directory to the PATH search.
    os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"
    path = os.pathsep.join(
        directory for directory in os.get_exec_path() if os.path.isabs(directory)
    )
    resolved = shutil.which(f"{name}.exe", path=path)
    if not resolved:
        raise FileNotFoundError(f"{name}.exe was not found on the installed Windows PATH")
    return resolved
