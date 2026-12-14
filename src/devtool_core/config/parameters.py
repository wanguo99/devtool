"""Single pass substitution for ordinary configuration fields."""
import re

from ..model import DevtoolError, text

VARIABLE = re.compile(r'\$(?:\{([A-Za-z_][A-Za-z_0-9]*)\}|([A-Za-z_][A-Za-z_0-9]*))')


def expand(value, variables, field):
    def replace(match):
        name = match[1] or match[2]
        if name not in variables:
            raise DevtoolError(f"{field}: undefined variable {name}")
        return str(variables[name])

    text(value, field)
    if "{{" in value or "$" in VARIABLE.sub("", value):
        raise DevtoolError(f"{field}: invalid variable expression")
    return text(VARIABLE.sub(replace, value), field)
