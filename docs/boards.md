# Taking a board

The lab owns every board. To use one yourself (a manual test, a RAM boot, a debugging session), take a lease
from the lab first; to run a gate, bench or smoke test, queue a job instead (`queue_job`) and let the lab take
the board. Lab jobs and sessions wait in one first-come line per board.

## With the MCP (`sgx-lab` server)

```text
acquire_board(box="<board>", holder="<this session's name>", purpose="<what you will do>", ttl_min=60, wait_s=120)
  -> {"granted": true, "lease": "L1a2b3c...", "expires_in_min": 60}
  -> {"granted": false, "held_by": {"holder": ..., "since": ..., "expires_in_min": ...}, "place_in_line": 2}
renew_board(lease="L1a2b3c...")                    # before it runs out; ttl_min to change the length
release_board(lease="L1a2b3c...")                  # done: the next in line gets the board
release_board(lease="L1a2b3c...", attention="oops in dmesg after insmod")   # see below
my_leases(holder="<this session's name>")         # what you hold, where you wait
list_boxes()                                       # every board's holder and line
```

## Without the MCP (sessions started before it was added)

The same calls over ssh; `acquire` exits 3 when the board is not yours yet:

```bash
ssh sgxlab@<lab-host> /srv/sgx-lab/app/bin/sgx-lab lease acquire <board> --holder "<session name>" --purpose "<what>" --ttl 60 --wait 120
```

```bash
ssh sgxlab@<lab-host> /srv/sgx-lab/app/bin/sgx-lab lease renew <lease id>
```

```bash
ssh sgxlab@<lab-host> /srv/sgx-lab/app/bin/sgx-lab lease release <lease id>
```

```bash
ssh sgxlab@<lab-host> /srv/sgx-lab/app/bin/sgx-lab lease list --holder "<session name>"
```

```bash
ssh sgxlab@<lab-host> /srv/sgx-lab/app/bin/sgx-lab lease show <lease id>
```

## Rules

- **Holder:** the session's own name (its title), the same on every call, so others know whom a board is
  waiting on. Calling `acquire` again with the same holder returns the lease you already hold.
- **TTL:** the lease ends on its own when it runs out, so a session that dies does not keep the board. Ask
  for what the step needs: 30-60 minutes for a manual test, longer (up to 12 hours) for a long run you watch,
  and renew at about two thirds of the way. A lease you no longer need: release it at once, do not let it
  run out.
- **Waiting:** `wait_s` (up to 600) waits in line inside the call. If you are not first yet, you keep your
  place only by asking again within 150 seconds; otherwise you drop out of the line.
- **Oops, wedge, a board that does not come back:** stop. Do not `reboot -f`, do not sysrq, do not retry in a
  loop. Call `release_board` with `attention=` and what happened: the board is marked `needs_attention` and
  stays held (its lease no longer expires) until a person looks at it and clears it (`clear_attention`).
  Then tell whoever started your session.
- **Power:** `power_cycle` works only where the board's plug allows it, and while you hold the board only
  with your lease id (`lease=`).
- **Flash:** the same rules as the lab's own jobs ([flash-wear.md](flash-wear.md)): work in tmpfs, and never
  write a board's NAND.
