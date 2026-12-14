"""Validate typed parameters, derived defaults and CLI option mappings."""
from __future__ import annotations

import re

from ..model import DevtoolError, NAME, SENSITIVE, Parameter, Option
from .schema import fields, mapping


def parse_parameters(data):
    parameters = {}
    for key, value in mapping(data.get("parameters", {}), "parameters").items():
        if not NAME.fullmatch(key) or SENSITIVE.search(key):
            raise DevtoolError(f"invalid parameter name: {key}")
        spec = fields(value, {"type", "default", "choices", "description", "derive", "fixed"}, f"parameter {key}")
        fixed = spec.get("fixed", False)
        if type(fixed) is not bool:
            raise DevtoolError(f"parameter {key}.fixed must be boolean")
        if fixed and "default" not in spec:
            raise DevtoolError(f"fixed parameter {key} requires an explicit default")
        kind = spec.get("type", "string")
        if kind not in ("string", "integer", "boolean"):
            raise DevtoolError(f"unknown parameter type for {key}: {kind!r}")
        choices = spec.get("choices", [])
        if not isinstance(choices, list):
            raise DevtoolError(f"choices for {key} must be an array")
        description = spec.get("description", "")
        if not isinstance(description, str):
            raise DevtoolError(f"description for {key} must be a string")
        parser = Parameter(kind)
        parsed = tuple(parser.parse(choice, key) for choice in choices)
        param = Parameter(kind, None, parsed, description)
        default = param.parse(spec["default"], key) if "default" in spec else None
        derive = spec.get("derive", "")
        derivations = {"half_cpus":"integer", "host_arch":"string", "utc_tag":"string", "project_root":"string",
                       "home":"string", "uid":"integer", "gid":"integer", "engine_version":"string"}
        if derive == "engine_version" and "default" in spec:
            raise DevtoolError(f"engine version cannot have a default for {key}")
        if isinstance(derive, dict):
            if "default" in spec:
                raise DevtoolError(f"invalid derived default for {key}")
            method = derive.get("kind")
            if method == "file_exists":
                fields(derive, {"kind", "path", "exists", "missing"}, f"parameter {key}.derive")
                if not isinstance(derive.get("path"), str) or not derive["path"] or "\0" in derive["path"]:
                    raise DevtoolError(f"invalid file probe for {key}")
                param.parse(derive.get("exists"), key)
                param.parse(derive.get("missing"), key)
            elif method == "first":
                fields(derive, {"kind", "parameters", "skip"}, f"parameter {key}.derive")
                refs = derive.get("parameters")
                if not isinstance(refs, list) or not refs or any(not isinstance(ref, str) for ref in refs):
                    raise DevtoolError(f"invalid parameter fallback for {key}")
                if not isinstance(derive.get("skip", [""]), list):
                    raise DevtoolError(f"invalid fallback exclusions for {key}")
            elif method == "shell_quote":
                fields(derive, {"kind", "parameter"}, f"parameter {key}.derive")
                if kind != "string" or not isinstance(derive.get("parameter"), str):
                    raise DevtoolError(f"invalid quoted parameter for {key}")
            elif method == "map":
                fields(derive, {"kind", "parameter", "values"}, f"parameter {key}.derive")
                if not isinstance(derive.get("parameter"), str) or not isinstance(derive.get("values"), dict):
                    raise DevtoolError(f"invalid mapped parameter for {key}")
                for value in derive["values"].values():
                    param.parse(value, key)
            elif method == "format":
                fields(derive, {"kind", "template"}, f"parameter {key}.derive")
                if kind != "string" or not isinstance(derive.get("template"), str):
                    raise DevtoolError(f"invalid formatted parameter for {key}")
            else:
                raise DevtoolError(f"invalid derived default for {key}")
        elif not isinstance(derive,str) or (derive and (derivations.get(derive)!=kind or "default" in spec)):
            raise DevtoolError(f"invalid derived default for {key}")
        parameters[key] = Parameter(kind, default, parsed, description, derive, fixed)
    for key, param in parameters.items():
        if isinstance(param.derive, dict):
            refs = param.derive.get("parameters", [param.derive["parameter"]] if "parameter" in param.derive else [])
            if any(ref not in parameters for ref in refs):
                raise DevtoolError(f"unknown derived parameter reference for {key}")
    return parameters


def parse_options(data, parameters):
    options = {}
    reserved = {"help","project","allow-providers","version","set","dry-run","check","json","timeout","interrupt-policy","termination-grace-seconds","config","profile","device","refresh"}
    for flag,value in mapping(data.get("options",{}),"options").items():
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]*",flag) or flag in reserved:
            raise DevtoolError(f"invalid or reserved project option {flag}")
        if isinstance(value,str):
            name, constant = value, None
        else:
            item=fields(value,{"parameter","value"},f"option {flag}")
            name,constant=item.get("parameter"),item.get("value")
            if "value" not in item: raise DevtoolError(f"option {flag} requires a constant value")
        if not isinstance(name,str) or name not in parameters:
            raise DevtoolError(f"option {flag} references unknown parameter")
        if constant is not None:
            constant=parameters[name].parse(constant,name)
        options[flag]=Option(name,constant)
    return options
