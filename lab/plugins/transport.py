"""Transport: run commands on a board and move files to and from its RAM. Nothing here writes flash:
callers pick tmpfs paths."""
import shlex
import subprocess
from . import Plugin, register, make
from ..config import CFG


class BoxGone(Exception):
    pass


class NotEnrolled(BoxGone):
    pass


class Transport(Plugin):
    def __init__(self, conf, board=None):
        super().__init__(conf, board)
        self.name = board["name"]
        self.ip = None
        self.disc = make("discovery", board.get("discovery"), board=board)

    def addr(self, refresh=False):
        if refresh or not self.ip:
            self.ip = self.disc.locate()
            if not self.ip:
                raise BoxGone(f"{self.name} is not on the network")
        return self.ip

    def out(self, cmd, timeout=120):
        return self.run(cmd, timeout=timeout, check=True).stdout

    def alive(self):
        try:
            return self.run("true", timeout=20, retries=1).returncode == 0
        except (BoxGone, TimeoutError):
            return False


@register("transport", "ssh")
class SSH(Transport):
    OPTS = ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
            "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=4"]

    def argv(self, cmd):
        opts = list(self.OPTS)
        if self.conf.get("legacy_rsa"):
            opts += ["-o", "HostKeyAlgorithms=+ssh-rsa", "-o", "PubkeyAcceptedAlgorithms=+ssh-rsa"]
        if self.conf.get("port"):
            opts += ["-p", str(self.conf["port"])]
        return ["ssh", "-i", CFG["ssh_key"]] + opts + [f"{self.conf.get('user', 'root')}@{self.addr()}", cmd]

    def run(self, cmd, timeout=120, input=None, check=False, retries=3, binary=False):
        """Retry only on connection failure (rc 255)."""
        last = None
        for i in range(retries):
            try:
                p = subprocess.run(self.argv(cmd), input=input, capture_output=True, timeout=timeout, text=not binary)
            except subprocess.TimeoutExpired as e:
                raise TimeoutError(f"{self.name}: '{cmd[:60]}' ran over {timeout}s") from e
            err = p.stderr if isinstance(p.stderr, str) else (p.stderr or b"").decode(errors="replace")
            if p.returncode == 255 and "Permission denied" in err:
                raise NotEnrolled(f"{self.name}: the lab key is not authorized there yet")
            if p.returncode != 255:
                if p.returncode == 0:
                    from .. import db
                    db.conn().execute("UPDATE boxes SET enrolled=1 WHERE name=? AND enrolled=0", (self.name,))
                if check and p.returncode != 0:
                    raise RuntimeError(f"{self.name}: '{cmd[:80]}' rc={p.returncode}: {err[-400:]}")
                return p
            last = err
            if i == 0:
                try:
                    self.addr(refresh=True)
                except BoxGone:
                    pass
        raise BoxGone(f"{self.name}: ssh failed: {(last or '')[-200:]}")

    def _pipe(self, cmd, stdin=None, stdout=None, timeout=900):
        p = subprocess.run(self.argv(cmd), stdin=stdin, stdout=stdout or subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=timeout)
        return p.returncode, p.stderr[-300:]

    def push(self, local, remote, timeout=600):
        with open(local, "rb") as f:
            rc, err = self._pipe(f"cat > {shlex.quote(remote)}", stdin=f, timeout=timeout)
        if rc:
            raise RuntimeError(f"{self.name}: push {remote} failed: {err!r}")

    # BusyBox tar may lack -z: gzip runs separately.
    def push_tar(self, local_tgz, remote_dir, timeout=900):
        with open(local_tgz, "rb") as f:
            rc, err = self._pipe(f"set -o pipefail; mkdir -p {shlex.quote(remote_dir)} && gzip -dc | tar xf - -C {shlex.quote(remote_dir)}",
                                 stdin=f, timeout=timeout)
        if rc:
            raise RuntimeError(f"{self.name}: unpack to {remote_dir} failed: {err!r}")

    def pull_tar(self, remote_dir, local_tgz, timeout=900):
        with open(local_tgz, "wb") as f:
            rc, _ = self._pipe(f"set -o pipefail; cd {shlex.quote(remote_dir)} && tar cf - . | gzip", stdout=f, timeout=timeout)
        return rc == 0


@register("transport", "adb")
class ADB(Transport):
    """Android boards on stock firmware (adb over TCP). Declared so inventories can name it; not written yet."""
    def run(self, *a, **k):
        raise NotImplementedError("adb transport: not implemented yet")


@register("transport", "serial-ssh")
class SerialOverSSH(Transport):
    """A console on a serial port of another host reached by ssh (for recovery reads). Not written yet."""
    def run(self, *a, **k):
        raise NotImplementedError("serial-over-ssh transport: not implemented yet")
