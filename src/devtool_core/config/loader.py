"""Read only the selected configuration."""
from ..model import Configuration, DevtoolError
from ..profile import load_entry
from .tasks import decode_tasks


def load(root, path):
    data = load_entry(path)
    if path.parent.name == "build":
        return Configuration(root, path, data, decode_tasks(data))
    if not isinstance(data.get("tasks"), dict):
        raise DevtoolError(f"{path.name}: expected deployment tasks")
    return Configuration(root, path, data)
