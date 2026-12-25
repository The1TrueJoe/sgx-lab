"""Power: switch a board off and on. The core checks policy (inventory policy.auto_power_cycle) before an
automatic cycle; a plugin also refuses anything its own config does not allow."""
import time
from . import Plugin, register
from . import kasa_proto as kasa
from .. import db


class PowerRefused(Exception):
    pass


@register("power", "none")
class NoPower(Plugin):
    def cycle(self, reason, off_secs=12):
        raise PowerRefused(f"{self.board['name']} has no remote power: a wedge needs hands")

    def state(self):
        return {"plugin": "none"}


@register("power", "kasa-hs1xx")
class KasaHS1xx(Plugin):
    """TP-Link Kasa HS100/HS110, legacy local protocol (TCP 9999, XOR autokey 171), found by alias.
    conf: alias, subnet, last_ip. The site's plugs.yaml must list the alias with may_cycle: true and
    powers: <this board>, or the plugin refuses."""
    def _check(self):
        from .. import inventory
        alias = self.conf["alias"]
        p = inventory.plugs().get(alias)
        if not p or not p.get("may_cycle") or p.get("powers") != self.board["name"]:
            raise PowerRefused(f"plug {alias!r} may not be switched for {self.board['name']} (plugs.yaml)")
        return alias, p

    def _ip(self, alias, p):
        last = db.gh_get(f"plug-ip:{alias}") or self.conf.get("last_ip") or p.get("last_ip")
        ip = kasa.find_alias(alias, self.conf.get("subnet") or p["subnet"], last)
        if not ip or kasa.sysinfo(ip).get("alias") != alias:
            raise PowerRefused(f"plug {alias!r} not found")
        db.gh_set(f"plug-ip:{alias}", ip)
        return ip

    def cycle(self, reason, off_secs=12):
        alias, p = self._check()
        ip = self._ip(alias, p)
        db.event(f"power cycle via {alias} ({ip}), off {off_secs}s: {reason}", box=self.board["name"], level="warn")
        kasa.relay(ip, False)
        time.sleep(off_secs)
        kasa.relay(ip, True)
        return {"plug": alias, "ip": ip, "off_secs": off_secs}

    def state(self):
        alias, p = self._check()
        ip = self._ip(alias, p)
        si = kasa.sysinfo(ip)
        return {"plug": alias, "ip": ip, "on": bool(si.get("relay_state")), "on_time": si.get("on_time")}
