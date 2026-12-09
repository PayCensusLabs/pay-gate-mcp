# -*- coding: utf-8 -*-
"""pay-gate CLI tests: demo, init paths, policy generation, MCP merge, doctor.
Run: python tests/test_cli.py"""
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAILED = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else " :: " + str(detail)[:300]))
    if not cond:
        FAILED.append(name)


def run(args, home, extra=None):
    env = dict(os.environ)
    env["PAY_GATE_HOME"] = home
    for k in ("GATE_POLICY", "GATE_AUDIT", "GATE_APPROVALS"):
        env.pop(k, None)
    env.update(extra or {})
    return subprocess.run([sys.executable, "-m", "paygate.cli"] + args,
                          cwd=ROOT, env=env, capture_output=True, text=True)


def new_home():
    return tempfile.mkdtemp(prefix="paygate_cli_test_")


def load(path):
    with open(path) as f:
        return json.load(f)


# T1 demo: five decision paths, no funds, chain intact
h = new_home()
r = run(["demo"], h)
out = r.stdout + r.stderr
check("T1 demo exit 0", r.returncode == 0, out)
check("T1 demo auto-approved", "auto-approved" in out)
check("T1 demo pending", "pending" in out)
check("T1 demo rejected", "rejected" in out)
check("T1 demo chain ok", "integrity OK" in out)

# T2 init demo wallet writes policy + wallet
h = new_home()
r = run(["init", "--wallet", "demo", "--yes", "--budget", "200",
         "--auto", "0.05", "--hard", "25",
         "--merchants", "pin:api.onesource.io"], h)
check("T2 init demo exit 0", r.returncode == 0, r.stdout + r.stderr)
pol = load(os.path.join(h, "policy.json"))
wal = load(os.path.join(h, "wallet.json"))
check("T2 policy apiVersion", pol.get("apiVersion") == "aspl/v0.1")
check("T2 budget 200", pol["budgets"][0]["monthly"] == 200.0)
check("T2 thresholds", pol["thresholds"] == {"autoApproveBelow": 0.05,
                                             "requireApprovalAbove": 25.0})
check("T2 pin", pol["allowlists"][0]["merchants"]["pinned"][0]["domain"]
      == "api.onesource.io")
check("T2 demo wallet", wal.get("backend") == "demo")
check("T2 verify ran", "verify: auto-approved" in r.stdout)

# T3 existing wallet path
h = new_home()
r = run(["init", "--wallet", "existing", "--yes", "--no-verify",
         "--address", "0x" + "1" * 40], h)
wal = load(os.path.join(h, "wallet.json"))
check("T3 existing exit 0", r.returncode == 0, r.stdout + r.stderr)
check("T3 existing backend", wal.get("backend") == "existing")
check("T3 existing address", wal.get("address") == "0x" + "1" * 40)

# T4 invalid thresholds refused (auto > hard)
h = new_home()
r = run(["init", "--wallet", "demo", "--yes", "--auto", "100",
         "--hard", "10"], h)
check("T4 invalid policy refused", r.returncode != 0,
      r.stdout + r.stderr)

# T5 MCP config merge preserves other servers
h = new_home()
cfg = os.path.join(h, "mcp.json")
with open(cfg, "w") as f:
    json.dump({"mcpServers": {"other": {"command": "x"}}}, f)
r = run(["init", "--wallet", "demo", "--yes", "--no-verify",
         "--mcp-config", cfg], h)
data = load(cfg)
check("T5 merge exit 0", r.returncode == 0, r.stdout + r.stderr)
check("T5 other preserved", data["mcpServers"].get("other") == {"command": "x"})
check("T5 pay-gate added", data["mcpServers"].get("pay-gate")
      == {"command": "pay-gate-mcp"})

# T6 bad MCP JSON is refused untouched
h = new_home()
cfg = os.path.join(h, "bad.json")
with open(cfg, "w") as f:
    f.write("{not json")
r = run(["init", "--wallet", "demo", "--yes", "--no-verify",
         "--mcp-config", cfg], h)
with open(cfg) as f:
    check("T6 bad json exit nonzero", r.returncode != 0)
    check("T6 bad json untouched", f.read() == "{not json")

# T7 doctor on a healthy setup
h = new_home()
run(["init", "--wallet", "demo", "--yes", "--no-verify"], h)
r = run(["doctor"], h)
check("T7 doctor exit 0", r.returncode == 0, r.stdout + r.stderr)
check("T7 doctor checks policy", "PASS policy valid" in r.stdout)

# T8 policy backup on second init
h = new_home()
run(["init", "--wallet", "demo", "--yes", "--no-verify"], h)
run(["init", "--wallet", "demo", "--yes", "--no-verify", "--budget", "50"], h)
baks = [f for f in os.listdir(h) if f.startswith("policy.json.bak-")]
check("T8 policy backed up", len(baks) == 1, os.listdir(h))

# T9 rotate refuses demo wallet
h = new_home()
run(["init", "--wallet", "demo", "--yes", "--no-verify"], h)
r = run(["wallet", "rotate", "--ack-backup"], h)
check("T9 rotate demo refused", r.returncode != 0, r.stdout + r.stderr)

# T10 local wallet (requires eth-account; skipped when absent)
try:
    import eth_account  # noqa: F401
    have_eth = True
except ImportError:
    have_eth = False

if have_eth:
    h = new_home()
    r = run(["init", "--wallet", "local", "--yes", "--ack-backup",
             "--no-verify"], h)
    wal = load(os.path.join(h, "wallet.json"))
    keyf = os.path.join(h, "agent.key")
    check("T10 local exit 0", r.returncode == 0, r.stdout + r.stderr)
    check("T10 local backend", wal.get("backend") == "local")
    check("T10 address shape", str(wal.get("address", "")).startswith("0x")
          and len(wal["address"]) == 42)
    check("T10 key file", os.path.exists(keyf))
    check("T10 recovery printed", "RECOVERY MATERIAL" in r.stdout)
    r = run(["wallet", "address"], h)
    check("T10 address cmd", r.stdout.strip() == wal["address"], r.stdout)
else:
    print("SKIP T10 local wallet (eth-account not installed)")

print("")
if FAILED:
    print("FAILED: %s" % ", ".join(FAILED))
    sys.exit(1)
print("ALL CLI TESTS PASSED")
