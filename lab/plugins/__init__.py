"""Plugin registry. The core knows nothing board-specific: every board-specific behavior is a plugin,
chosen per board in the site inventory.

Kinds: discovery, transport, power, board, source, suite, reporter.
A plugin is a class registered with @register(kind, name). Built-ins live in this package; a site adds
its own as *.py files in plugins_dir, or as a Python entry point in the group "sgx_lab.plugins".
"""
import glob
import importlib
import importlib.util
import os
import threading

KINDS = ("discovery", "transport", "power", "board", "source", "suite", "reporter")
_REG = {k: {} for k in KINDS}
_loaded = False
_load_lock = threading.Lock()


def register(kind, name):
    if kind not in KINDS:
        raise ValueError(f"unknown plugin kind {kind}")

    def deco(cls):
        cls.plugin_kind, cls.plugin_name = kind, name
        _REG[kind][name] = cls
        return cls
    return deco


def load_all():
    # Jobs resolve in threads: the flag goes up only once the registry is full.
    global _loaded
    if _loaded:
        return
    with _load_lock:
        if not _loaded:
            _load()
            _loaded = True


def _load():
    for m in ("discovery", "transport", "power", "boards", "sources", "suites", "reporters"):
        importlib.import_module(f"{__name__}.{m}")
    from ..config import CFG
    d = CFG.get("plugins_dir")
    if d and os.path.isdir(d):
        for p in sorted(glob.glob(os.path.join(d, "*.py"))):
            spec = importlib.util.spec_from_file_location(f"sgx_lab_site_{os.path.basename(p)[:-3]}", p)
            spec.loader.exec_module(importlib.util.module_from_spec(spec))
    try:
        from importlib.metadata import entry_points
        for ep in entry_points(group="sgx_lab.plugins"):
            ep.load()
    except Exception:
        pass


def get(kind, name):
    load_all()
    try:
        return _REG[kind][name]
    except KeyError:
        raise KeyError(f"no {kind} plugin {name!r} (have: {', '.join(sorted(_REG[kind]))})") from None


def make(kind, conf, **kw):
    """Instantiate the plugin a config block names: {"plugin": name, ...options}."""
    conf = dict(conf or {})
    name = conf.pop("plugin", None) or "none"
    return get(kind, name)(conf, **kw)


def available():
    load_all()
    return {k: sorted(v) for k, v in _REG.items()}


class Plugin:
    """Base: conf is the board's config block for this plugin (minus "plugin")."""
    def __init__(self, conf, board=None):
        self.conf = conf
        self.board = board
