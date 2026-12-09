#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pay-gate — onboarding CLI for pay-gate-mcp.

Commands:
  pay-gate init      guided setup: wallet, policy, MCP config, verification
  pay-gate wallet    new | address | backup | rotate
  pay-gate doctor    diagnose the local setup
  pay-gate demo      try the policy engine with zero funds (temp sandbox)

The CLI automates setup; it never takes custody. Keys generated locally stay
on this machine (owner-only file). No telemetry, no network except the
optional rank cache the policy engine already uses.
"""
import argparse
import json
import os
import shutil
import sys
import tempfile
import time

from . import __version__
from . import gate_policy as gp

AGENT_DEFAULT = os.environ.get("PAY_GATE_AGENT", "agent:local:default")
SNIPPET = {"mcpServers": {"pay-gate": {"command": "pay-gate-mcp"}}}

MCP_CANDIDATES = [
    ("Claude Desktop (Windows)", os.path.join(os.environ.get("APPDATA", ""),
                                              "Claude", "claude_desktop_config.json")),
    ("Claude Desktop (macOS)", os.path.expanduser(
        "~/Library/Application Support/Claude/claude_desktop_config.json")),
    ("Claude Desktop (Linux)", os.path.expanduser(
        "~/.config/Claude/claude_desktop_config.json")),
    ("Claude Code", os.path.expanduser("~/.claude.json")),
    ("Cursor", os.path.expanduser("~/.cursor/mcp.json")),
    ("Windsurf", os.path.expanduser(
        "~/.codeium/windsurf/mcp_config.json")),
    ("project .mcp.json", os.path.join(os.getcwd(), ".mcp.json")),
]


# ---------- helpers ----------

def _wallet_path():
    return os.path.join(gp.HOME, "wallet.json")


def _key_path():
    return os.path.join(gp.HOME, "agent.key")


def _read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write_json(path, obj, mode=None):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=1)
    if mode is not None:
        try:
            os.chmod(tmp, mode)
        except OSError:
            pass
    os.replace(tmp, path)


def _backup(path):
    if os.path.exists(path):
        dst = "%s.bak-%s" % (path, time.strftime("%Y%m%d-%H%M%S"))
        shutil.copy2(path, dst)
        return dst
    return None


def _ask(prompt, default):
    if default is not None:
        prompt = "%s [%s]: " % (prompt, default)
    else:
        prompt = "%s: " % prompt
    try:
        val = input(prompt).strip()
    except EOFError:
        val = ""
    return val if val else default


def _confirm(question):
    try:
        return input("%s [y/N]: " % question).strip().lower() in ("y", "yes")
    except EOFError:
        return False


def _money(x):
    try:
        return "%.4f" % float(x)
    except (TypeError, ValueError):
        return str(x)


# ---------- wallet ----------

def _new_local_wallet(ack_backup):
    try:
        from eth_account import Account
    except ImportError:
        sys.exit("Local wallet generation needs eth-account:\n"
                 "  pip install 'pay-gate-mcp[wallet]'\n"
                 "Or use --wallet existing / --wallet demo to skip the key.")
    acct = Account.create()
    key_hex = acct.key.hex()
    if not key_hex.startswith("0x"):
        key_hex = "0x" + key_hex
    os.makedirs(gp.HOME, exist_ok=True)
    key_file = _key_path()
    with open(key_file, "w") as f:
        f.write(key_hex + "\n")
    try:
        os.chmod(key_file, 0o600)
    except OSError:
        pass
    _write_json(_wallet_path(), {
        "backend": "local",
        "address": acct.address,
        "created": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()),
        "keyFile": key_file,
    })
    print("")
    print("  LOCAL WALLET CREATED (self-custody)")
    print("  address: %s" % acct.address)
    print("  key file: %s (owner-only)" % key_file)
    print("")
    print("  RECOVERY MATERIAL — this is printed once, save it now:")
    print("  %s" % key_hex)
    print("")
    print("  This is a hot wallet for a small float, not the treasury.")
    print("  If this key is lost with no backup, the float is gone.")
    print("")
    if not ack_backup:
        typed = ""
        try:
            typed = input("Type I HAVE SAVED IT to confirm backup: ").strip()
        except EOFError:
            typed = ""
        if typed != "I HAVE SAVED IT":
            print("Backup not confirmed. The key file is still on disk; "
                  "run 'pay-gate wallet backup' to print it again.")
            return False
    return True


def _use_existing_wallet(address):
    if not address:
        sys.exit("--address is required with --wallet existing")
    if not address.startswith("0x") or len(address) != 42:
        print("warning: '%s' does not look like a 0x address" % address)
    _write_json(_wallet_path(), {
        "backend": "existing",
        "address": address,
        "created": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()),
    })
    print("wallet: existing signer at %s (Gate never sees its key)" % address)
    return True


def _use_demo_wallet():
    _write_json(_wallet_path(), {
        "backend": "demo",
        "address": "0xdemo",
        "note": "no real wallet; gate decisions work, payments do not",
        "created": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()),
    })
    print("wallet: demo mode (no key, no funds) — decisions and audit work; "
          "nothing can be paid.")
    return True


def _wallet():
    return _read_json(_wallet_path())


# ---------- policy ----------

def _parse_merchants(spec):
    pins, floor = [], None
    for part in (spec or "").split(","):
        part = part.strip()
        if not part:
            continue
        if part.startswith("pin:"):
            pins.append(part[4:].strip())
        elif part.startswith("trust:"):
            floor = float(part[6:])
        else:
            pins.append(part)
    return pins, floor


def _build_policy(agent, budget, auto, hard, pins, floor, rails):
    pol = {
        "apiVersion": "aspl/v0.1",
        "kind": "SpendPolicy",
        "metadata": {
            "name": "local-init",
            "note": "Generated by pay-gate init. Budgets are enforced from "
                    "the local audit chain; keys are never held here.",
        },
        "subjects": [{"agent": agent}],
        "budgets": [{"scope": agent, "currency": "USD",
                     "monthly": float(budget)}],
        "allowlists": [{
            "scope": agent,
            "rails": rails,
            "merchants": {
                "pinned": [{"domain": d} for d in pins],
                "trustRank": ({"min": floor} if floor is not None else None),
            },
        }],
        "thresholds": {"autoApproveBelow": float(auto),
                       "requireApprovalAbove": float(hard)},
    }
    if pol["allowlists"][0]["merchants"]["trustRank"] is None:
        del pol["allowlists"][0]["merchants"]["trustRank"]
    return pol


def _validate(pol):
    from .server import _validate_policy
    return _validate_policy(pol)


def _write_policy(pol, path):
    err = _validate(pol)
    if err:
        sys.exit("policy invalid: %s" % err)
    bak = _backup(path)
    if bak:
        print("policy: previous file backed up to %s" % bak)
    _write_json(path, pol)
    print("policy: written to %s" % path)
    print("  budget %s/mo | auto <= %s | hard cap %s | pins %s | trust floor %s"
          % (_money(pol["budgets"][0]["monthly"]),
             _money(pol["thresholds"]["autoApproveBelow"]),
             _money(pol["thresholds"]["requireApprovalAbove"]),
             ",".join(pins_of(pol)) or "-",
             floor_of(pol)))
    return path


def pins_of(pol):
    out = []
    for al in pol.get("allowlists", []):
        for m in (al.get("merchants") or {}).get("pinned", []):
            if m.get("domain"):
                out.append(m["domain"])
    return out


def floor_of(pol):
    for al in pol.get("allowlists", []):
        tr = (al.get("merchants") or {}).get("trustRank")
        if tr is not None:
            return tr.get("min")
    return "-"


# ---------- MCP config ----------

def _detect_mcp():
    found = []
    for label, path in MCP_CANDIDATES:
        if path and os.path.exists(path):
            found.append((label, path))
    return found


def _merge_mcp(path):
    data = _read_json(path)
    if data is None:
        sys.exit("cannot read %s as JSON — not touching it. "
                 "Add this entry manually:\n%s"
                 % (path, json.dumps(SNIPPET, indent=2)))
    if not isinstance(data, dict):
        sys.exit("unexpected JSON shape in %s — not touching it." % path)
    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        servers = {}
        data["mcpServers"] = servers
    servers["pay-gate"] = {"command": "pay-gate-mcp"}
    bak = _backup(path)
    _write_json(path, data)
    print("mcp: pay-gate entry written to %s%s"
          % (path, (" (backup %s)" % bak) if bak else ""))
    return path


def _print_snippet():
    print("mcp: add this to your agent's MCP config:")
    print(json.dumps(SNIPPET, indent=2))


# ---------- verify ----------

def _verify(policy):
    """One offline-friendly decision against a temp audit file; does not
    pollute the real audit chain. A rejection is reported as a hint, not a
    failure — a strict policy is a valid setup."""
    tmpdir = tempfile.mkdtemp(prefix="pay-gate-verify-")
    try:
        pins = pins_of(policy)
        resource = "https://%s/verify" % pins[0] if pins else None
        if not resource:
            try:
                with open(gp._rank_cache()) as f:
                    ranked = json.load(f).get("ranked") or []
                for e in ranked:
                    if e.get("domain"):
                        resource = "https://%s/verify" % e["domain"]
                        break
            except (OSError, ValueError):
                pass
        if not resource:
            print("verify: engine loads; no ranked payee available yet — "
                  "skipped the sample decision")
            return True
        audit = os.path.join(tmpdir, "audit.jsonl")
        d = gp.evaluate(AGENT_DEFAULT, resource, 0.01, rail="x402",
                        policy=policy, audit_path=audit)
        print("verify: %s | %s" % (d.get("status"), d.get("reason", "")[:90]))
        ok, msg = gp.verify_chain(audit)
        print("verify: audit chain %s (%s)" % ("OK" if ok else "BROKEN", msg))
        if d.get("status") == "rejected":
            print("verify: note — this policy currently rejects the sample "
                  "payee. Pin a merchant or set a trust floor before paying.")
        return ok
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


# ---------- commands ----------

def cmd_init(args):
    print("pay-gate init %s" % __version__)
    os.makedirs(gp.HOME, exist_ok=True)

    wallet = _wallet()
    mode = args.wallet
    if mode is None:
        if wallet:
            print("wallet: found %s (%s)" % (wallet.get("backend"),
                                             wallet.get("address")))
            mode = "keep"
        elif args.yes:
            mode = "demo"
        else:
            print("")
            print("Choose a wallet for the agent:")
            print("  1) local    self-custody key on this machine (small float)")
            print("  2) existing point Gate at a wallet you already have")
            print("  3) demo     no wallet at all — try the gate for free")
            pick = _ask("Choice", "3")
            mode = {"1": "local", "2": "existing", "3": "demo"}.get(pick, "demo")

    if mode == "local":
        if not _new_local_wallet(args.ack_backup):
            return 3
    elif mode == "existing":
        addr = args.address or _ask("Wallet address (0x...)", None)
        _use_existing_wallet(addr)
    elif mode == "demo":
        _use_demo_wallet()
    # mode == "keep": reuse the wallet already on disk

    agent = args.agent or AGENT_DEFAULT
    pins, floor = _parse_merchants(args.merchants)
    if floor is None:
        floor = 0.5  # same conservative default as the server policy
    budget, auto, hard = float(args.budget), float(args.auto), float(args.hard)
    if not args.yes:
        budget = _ask("Monthly budget (USD)", args.budget)
        auto = _ask("Auto-approve below (USD)", args.auto)
        hard = _ask("Hard cap per payment (USD)", args.hard)
        pins_in = _ask("Pinned merchants (comma separated, blank = none)",
                       ",".join(pins))
        pins, _ = _parse_merchants(pins_in)
        floor_in = _ask("Trust Rank floor (0-1, 'none' = pin-only)", floor)
        floor = float(floor_in) if str(floor_in).strip().lower() not in (
            "", "none", "null") else None
        budget, auto, hard = float(budget), float(auto), float(hard)

    pol = _build_policy(agent, budget, auto, hard, pins, floor,
                        ["x402", "base", "tempo", "solana"])
    policy_path = args.policy_out or gp.POLICY_PATH
    _write_policy(pol, policy_path)

    found = _detect_mcp()
    if found:
        print("mcp: detected %s" % ", ".join("%s (%s)" % (l, p)
                                             for l, p in found))
    if args.mcp_config:
        _merge_mcp(args.mcp_config)
    elif args.write:
        if not found:
            _print_snippet()
        else:
            _merge_mcp(found[0][1])
    else:
        _print_snippet()

    if not args.no_verify:
        if not _verify(pol):
            print("verify: FAILED — check the policy and wallet above.")
            return 1

    w = _wallet() or {}
    print("")
    print("next steps:")
    if w.get("backend") == "local":
        print("  fund %s with a small float (<= your monthly budget)" % w["address"])
    elif w.get("backend") == "demo":
        print("  try it: pay-gate demo   (no funds needed)")
        print("  when ready for real payments, rerun: pay-gate init --wallet local")
    elif w.get("backend") == "existing":
        print("  agent signs with your existing wallet at %s" % w.get("address"))
    print("  wire your agent to the pay-gate MCP server and call "
          "gate_propose_payment")
    print("  diagnostics any time: pay-gate doctor")
    return 0


def cmd_wallet(args):
    action = args.action
    if action == "new":
        if _wallet() and not args.force:
            sys.exit("a wallet already exists at %s (use --force or "
                     "'pay-gate wallet rotate')" % _wallet_path())
        return 0 if _new_local_wallet(args.ack_backup) else 3
    if action == "address":
        w = _wallet()
        if not w:
            sys.exit("no wallet configured — run 'pay-gate init'")
        print(w.get("address"))
        return 0
    if action == "backup":
        w = _wallet()
        if not w or w.get("backend") != "local":
            sys.exit("no local wallet to back up (backend: %s)"
                     % (w or {}).get("backend", "none"))
        if not os.path.exists(_key_path()):
            sys.exit("key file missing: %s" % _key_path())
        if not args.yes and not _confirm("Print the private key to the terminal?"):
            return 1
        with open(_key_path()) as f:
            print("address: %s" % w.get("address"))
            print("key: %s" % f.read().strip())
        print("Store it offline. Anyone with this key controls the float.")
        return 0
    if action == "rotate":
        w = _wallet()
        if not w or w.get("backend") != "local":
            sys.exit("rotate only applies to a local wallet")
        bak = _backup(_key_path())
        _backup(_wallet_path())
        print("old key archived: %s" % (bak or "none"))
        if not _new_local_wallet(args.ack_backup):
            return 3
        print("policy unchanged — the agent resumes with the same rules.")
        return 0
    sys.exit("unknown wallet action")


def cmd_doctor(args):
    checks = []

    def add(name, ok, detail=""):
        checks.append((name, ok, detail))
        print(("PASS " if ok else "FAIL ") + name + (" :: %s" % detail if detail else ""))

    add("home directory", os.path.isdir(gp.HOME) and os.access(gp.HOME, os.W_OK),
        gp.HOME)
    pol = gp.load_policy(gp.POLICY_PATH)
    add("policy file", pol is not None, gp.POLICY_PATH)
    if pol is not None:
        err = _validate(pol)
        add("policy valid", err is None, err or "")
    if os.path.exists(gp.AUDIT_PATH):
        ok, msg = gp.verify_chain(gp.AUDIT_PATH)
    else:
        ok, msg = True, "no events yet"
    add("audit chain", ok, msg)
    w = _wallet()
    add("wallet configured", w is not None,
        "%s %s" % (w.get("backend"), w.get("address")) if w else "run pay-gate init")
    if w and w.get("backend") == "local":
        add("key file present", os.path.exists(_key_path()), _key_path())
    rank = os.path.join(gp.HOME, "rank.json")
    add("trust rank cache", True,
        rank if os.path.exists(rank) else "not cached yet (fetched on first decision)")
    add("version", True, __version__)
    critical = [c for c in checks if c[0] in
                ("home directory", "policy file", "policy valid", "audit chain")]
    return 0 if all(ok for _, ok, _ in critical) else 1


DEMO_POLICY = {
    "apiVersion": "aspl/v0.1",
    "kind": "SpendPolicy",
    "metadata": {"name": "demo"},
    "budgets": [{"scope": AGENT_DEFAULT, "currency": "USD", "monthly": 100.0}],
    "allowlists": [{
        "scope": AGENT_DEFAULT,
        "rails": ["x402"],
        "merchants": {"pinned": [{"domain": "api.onesource.io"}]},
    }],
    "thresholds": {"autoApproveBelow": 0.05, "requireApprovalAbove": 50.0},
}

DEMO_CASES = [
    ("small routine payment", "https://api.onesource.io/data", 0.02, "x402"),
    ("mid-size payment (needs approval)", "https://api.onesource.io/report", 5.0, "x402"),
    ("above hard cap", "https://api.onesource.io/bulk", 80.0, "x402"),
    ("rail not permitted", "https://api.onesource.io/data", 1.0, "bank"),
    ("merchant not pinned", "https://unknown-shop.example/x", 1.0, "x402"),
]


def cmd_demo(args):
    tmp = tempfile.mkdtemp(prefix="pay-gate-demo-")
    real_rank = gp.RANK_CACHE
    try:
        gp.RANK_CACHE = os.path.join(tmp, "rank.json")
        with open(gp.RANK_CACHE, "w") as f:
            json.dump({"ranked": []}, f)
        audit = os.path.join(tmp, "audit.jsonl")
        print("pay-gate demo %s — sandbox, no funds, no keys, no network" % __version__)
        print("policy: budget 100/mo | auto <= 0.05 | hard cap 50 | "
              "rail x402 | pin api.onesource.io")
        print("")
        for label, resource, amount, rail in DEMO_CASES:
            d = gp.evaluate(AGENT_DEFAULT, resource, amount, rail=rail,
                            policy=DEMO_POLICY, audit_path=audit)
            print("  %-38s %-9s %-13s %s" % (label, "$%.2f" % amount,
                                             d.get("status"),
                                             (d.get("reason") or "")[:70]))
        print("")
        ok, msg = gp.verify_chain(audit)
        print("audit: 5 decisions written to a temp chain — integrity %s (%s)"
              % ("OK" if ok else "BROKEN", msg))
        print("")
        print("What just happened:")
        print("  - every intent was decided BEFORE any money moved")
        print("  - 'pending' would open a localhost approval page in real use")
        print("  - the audit chain is hash-linked; edits break verification")
        print("")
        print("Next: pay-gate init   (wire this into your agent in ~2 minutes)")
        if args.keep:
            print("sandbox kept at %s" % tmp)
            return 0
        return 0
    finally:
        if not args.keep:
            shutil.rmtree(tmp, ignore_errors=True)
        gp.RANK_CACHE = real_rank


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="pay-gate",
        description="Onboarding and diagnostics for pay-gate-mcp. "
                    "Never touches funds or holds keys.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("init", help="guided setup: wallet, policy, MCP, verify")
    p.add_argument("--wallet", choices=["local", "existing", "demo"])
    p.add_argument("--address", help="wallet address for --wallet existing")
    p.add_argument("--agent", default=AGENT_DEFAULT)
    p.add_argument("--budget", type=float, default=100.0)
    p.add_argument("--auto", type=float, default=0.10,
                   help="auto-approve below this amount")
    p.add_argument("--hard", type=float, default=50.0,
                   help="hard cap per payment")
    p.add_argument("--merchants", default="",
                   help="pin:domain,trust:0.5 (comma separated)")
    p.add_argument("--policy-out", default=None)
    p.add_argument("--mcp-config", default=None)
    p.add_argument("--write", action="store_true",
                   help="merge the MCP entry into the detected config")
    p.add_argument("--no-verify", action="store_true")
    p.add_argument("--yes", action="store_true")
    p.add_argument("--ack-backup", action="store_true")
    p.set_defaults(fn=cmd_init)

    p = sub.add_parser("wallet", help="wallet operations")
    p.add_argument("action", choices=["new", "address", "backup", "rotate"])
    p.add_argument("--force", action="store_true")
    p.add_argument("--yes", action="store_true")
    p.add_argument("--ack-backup", action="store_true")
    p.set_defaults(fn=cmd_wallet)

    p = sub.add_parser("doctor", help="diagnose the local setup")
    p.set_defaults(fn=cmd_doctor)

    p = sub.add_parser("demo", help="try the gate with zero funds")
    p.add_argument("--keep", action="store_true")
    p.set_defaults(fn=cmd_demo)

    args = ap.parse_args(argv)
    if not getattr(args, "fn", None):
        ap.print_help()
        return 0
    return args.fn(args) or 0


if __name__ == "__main__":
    sys.exit(main())
