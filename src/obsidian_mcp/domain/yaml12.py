"""Read and write YAML scalars the way Obsidian does (YAML 1.2).

PyYAML follows YAML 1.1, which reads 12:30 as 750, 01234 as 668 and yes as true.
Writing such a value back would corrupt it.
"""

from __future__ import annotations

import re

import yaml

_INT, _FLOAT, _BOOL = (f"tag:yaml.org,2002:{name}" for name in ("int", "float", "bool"))
_NUMBER_START = list("-+.0123456789")
_OCTAL_INT = re.compile(r"0o[0-7]+$")
_EXPONENT_FLOAT = re.compile(r"[-+]?(?:\.[0-9]+|(?:0|[1-9][0-9]*)(?:\.[0-9]*)?)[eE][-+]?[0-9]+$")


class Yaml12Loader(yaml.SafeLoader):
    """Numbers with leading zeros stay text, so that no digits are lost."""

    yaml_implicit_resolvers = {
        first: [item for item in items if item[0] not in {_INT, _FLOAT, _BOOL}]
        for first, items in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }


Yaml12Loader.add_implicit_resolver(
    _BOOL, re.compile(r"(?:true|True|TRUE|false|False|FALSE)$"), list("tTfF")
)
Yaml12Loader.add_implicit_resolver(
    _INT, re.compile(r"(?:[-+]?(?:0|[1-9][0-9]*)|0x[0-9a-fA-F]+)$"), _NUMBER_START
)
Yaml12Loader.add_implicit_resolver(_INT, _OCTAL_INT, ["0"])
Yaml12Loader.add_implicit_resolver(
    _FLOAT,
    re.compile(
        r"(?:[-+]?(?:\.[0-9]+|(?:0|[1-9][0-9]*)\.[0-9]*)"
        r"|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$"
    ),
    _NUMBER_START,
)
Yaml12Loader.add_implicit_resolver(_FLOAT, _EXPONENT_FLOAT, _NUMBER_START)


class Yaml12Dumper(yaml.SafeDumper):
    """Quotes text that either YAML version would read as another type."""

    def ignore_aliases(self, data):
        return True


Yaml12Dumper.add_implicit_resolver(_INT, _OCTAL_INT, ["0"])
Yaml12Dumper.add_implicit_resolver(_FLOAT, _EXPONENT_FLOAT, _NUMBER_START)
