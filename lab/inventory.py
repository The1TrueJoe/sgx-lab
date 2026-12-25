"""Board inventory: one YAML file per board in the site's inventory_dir (never in this repo; see
inventory/example/ and docs/inventory.md), plus plugs.yaml for power plugs. Each board names the plugin
for each kind and its options."""
import glob
import os
import yaml
from .config import CFG

PUBLIC_CORE = {"sgx530": "SGX530", "sgx531": "SGX531", "sgx535": "SGX535", "sgx540": "SGX540",
               "sgx544": "SGX544", "sgx545": "SGX545"}
REQUIRED = ("name", "core", "soc", "public_name", "discovery")
DEFAULT = {"transport": {"plugin": "ssh"}, "power": {"plugin": "none"}, "board": {"plugin": "running"}}


class InventoryError(Exception):
    pass


def _load(path):
    with open(path) as f:
        return yaml.safe_load(f) or {}


def validate(b, path="?"):
    miss = [k for k in REQUIRED if k not in b]
    if miss:
        raise InventoryError(f"{path}: missing {', '.join(miss)}")
    pol = b.setdefault("policy", {})
    for k in ("auto_power_cycle", "unattended_reboot", "unattended_ramboot"):
        pol.setdefault(k, False)
    pol.setdefault("max_job_hours", 6)
    b.setdefault("suites", {})
    b.setdefault("sources", {})
    b.setdefault("storage", {})
    return b


def boxes(d=None):
    out = {}
    for p in sorted(glob.glob(os.path.join(d or CFG["inventory_dir"], "*.yaml"))):
        if os.path.basename(p) == "plugs.yaml":
            continue
        b = validate(_load(p), p)
        out[b["name"]] = b
    return out


def box(name):
    b = boxes().get(name)
    if not b:
        raise KeyError(f"no board {name!r} (have: {', '.join(boxes())})")
    return b


def plugs():
    p = os.path.join(CFG["inventory_dir"], "plugs.yaml")
    return _load(p).get("plugs", {}) if os.path.exists(p) else {}


def boxes_for_core(core):
    return [b for b in boxes().values() if b["core"] == core]


def public_board(b):
    """A board in public text: core and SoC only, never its local name."""
    return f"{PUBLIC_CORE.get(b['core'], b['core'])} on {b['public_name']}"


def conf(b, kind):
    return dict(b.get(kind) or DEFAULT.get(kind) or {})


def plugin(b, kind, **kw):
    from . import plugins
    return plugins.make(kind, conf(b, kind), board=b, **kw)


def suite(b, name):
    from . import plugins
    c = dict(b["suites"].get(name) or {})
    c.setdefault("plugin", name)
    return plugins.make("suite", c, board=b)


def suites_of(b, shape):
    from . import plugins
    out = []
    for name in b["suites"]:
        s = suite(b, name)
        if s.shape == shape:
            out.append((name, s))
    return out


def source(b, role):
    from . import plugins
    c = dict(b["sources"].get(role) or {})
    if not c:
        raise KeyError(f"{b['name']} has no {role} source")
    return plugins.make("source", c, board=b, role=role)
