"""Map historical workers.* imports onto the lws modular monolith packages."""

import importlib
import pkgutil
import sys

ALIASES = {
    "workers.writer": "lws.ledger",
    "workers.reconciliation": "lws.billing",
    "workers.admin": "lws.console",
}


def install(old_name):
    new_name = ALIASES[old_name]
    package = importlib.import_module(new_name)
    shim = sys.modules[old_name]
    if getattr(package, "__path__", None) is None:
        return package
    for info in pkgutil.walk_packages(package.__path__, new_name + "."):
        leaf = info.name.rsplit(".", 1)[-1]
        if leaf in {"__main__", "pilot_check", "recompare", "corrections"}:
            continue
        module = importlib.import_module(info.name)
        alias = old_name + info.name[len(new_name):]
        sys.modules[alias] = module
        parent_name, _, attr = alias.rpartition(".")
        parent = sys.modules.get(parent_name, shim)
        setattr(parent, attr, module)
    return package
