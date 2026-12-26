"""Settings. The site's own file (/etc/sgx-lab/lab.yaml, or $SGXLAB_CONFIG) holds everything local:
inventory location, private words for the public-text scrubber, subnets. No secrets: those are in the
age store (docs/credentials.md)."""
import os
import yaml

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DEFAULTS = {
    "state_dir": "/srv/sgx-lab/state",
    "jobs_dir": "/srv/sgx-lab/jobs",
    "cache_dir": "/srv/sgx-lab/cache",
    "secrets_dir": "/srv/sgx-lab/secrets",
    "identity": "/home/sgxlab/.config/sgx-lab/age-identity.txt",
    "ssh_key": "/home/sgxlab/.ssh/id_ed25519",
    "inventory_dir": "/etc/sgx-lab/inventory",
    "plugins_dir": "/etc/sgx-lab/plugins",     # site plugins (*.py), loaded after the built-ins
    "http_bind": "0.0.0.0",
    "http_port": 8545,
    "http_allow": ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8"],
    "lab_ip": None,              # address boards use to reach the lab; default: route source toward the board
    "repo": "The1TrueJoe/powervr_sgx",
    "poll_secs": 120,
    "allow_authors": [],
    "maintainers": [],
    "approve_label": "lab: approve",
    "bench_with_gate": False,        # queue the perf run for every PR that gets a gate (the fast lane needs it)
    "history": None,                 # perf history of the base branch (lab/history.py)
    "rerun_label": "lab: rerun",     # a maintainer's: run the PR head's finished lab jobs again
    "wait_box_hours": 8,             # a job no board took in this time ends as error
    "live_cores": [],            # cores whose PR labels the lab acts on (none until proven end to end)
    "reporter": "dry-run",       # github-status once a token is stored
    "github_token_expires": None,  # "YYYY-MM-DD": fallback until GitHub's own expiry header has been seen
    "token_warn_days": 14,
    "private_words": [],         # never in public text (local board names, project names, hostnames)
}


def path():
    return os.environ.get("SGXLAB_CONFIG", "/etc/sgx-lab/lab.yaml")


def load():
    cfg = dict(DEFAULTS)
    p = path()
    if os.path.exists(p):
        with open(p) as f:
            cfg.update(yaml.safe_load(f) or {})
    return cfg


CFG = load()
