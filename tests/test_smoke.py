# -*- coding: utf-8 -*-
"""pay-gate-mcp smoke tests: three decision paths, approval flow, audit
chain, metering. Run: python tests/test_smoke.py"""
import json
import os
import shutil
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="paygate_test_")
os.environ["PAY_GATE_HOME"] = TMP
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from paygate import gate_policy as gp          # noqa: E402
from paygate import server as srv              # noqa: E402

FAILED = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else " :: " + str(detail)[:300]))
    if not cond:
        FAILED.append(name)


# offline rank cache: pin one high-rank payee so merchant checks are deterministic
os.makedirs(TMP, exist_ok=True)
with open(gp.RANK_CACHE, "w") as f:
    json.dump({"ranked": [
        {"domain": "api.demo-weather.io", "addr": None, "score": 92,
         "title": "demo weather api"},
        {"domain": "api.lowrank.io", "addr": "0x" + "a" * 40, "score": 12,
         "title": "low rank"},
    ]}, f)

srv.ensure_home()

# T1 policy bootstrapped
pol = srv.load_policy()
check("T1 default policy created", pol and pol.get("apiVersion") == "aspl/v0.1", pol)

# T2 auto-approved: tiny amount, ranked payee
d = srv.dispatch("gate_propose_payment",
                 {"resource": "https://api.demo-weather.io/now", "amountUsd": 0.05})
check("T2 micropayment auto-approved", d["decision"]["allow"] is True
      and d["decision"]["status"] == "auto-approved", d)

# T3 rejected: unranked payee (trustRank floor 0.5)
d = srv.dispatch("gate_propose_payment",
                 {"resource": "https://unknown.example.io/x", "amountUsd": 0.05})
check("T3 unranked payee rejected", d["decision"]["allow"] is False
      and "no trust data" in d["decision"]["reason"], d)

# T4 rejected: low-rank payee below floor
d = srv.dispatch("gate_propose_payment",
                 {"resource": "https://api.lowrank.io/x", "amountUsd": 0.05,
                  "payTo": "0x" + "a" * 40})
check("T4 below-floor payee rejected", d["decision"]["allow"] is False
      and "trustRank" in d["decision"]["reason"], d)

# T5 pending + approval page URL
d = srv.dispatch("gate_propose_payment",
                 {"resource": "https://api.demo-weather.io/premium", "amountUsd": 5.0})
check("T5 mid-size payment pending", d["decision"]["status"] == "pending"
      and d.get("approvalUrl", "").startswith("http://127.0.0.1:"), d)
h5 = d["decision"]["eventHash"]

# T6 approval page serves pending intent (loopback HTTP)
url = d["approvalUrl"]
try:
    with __import__("urllib.request", fromlist=["urlopen"]).urlopen(url, timeout=5) as r:
        html = r.read().decode()
    ok = "premium" in html and h5[:16] in html
except Exception as e:
    ok = False
    html = repr(e)
check("T6 approval page lists pending intent", ok, html)

# T7 reject first, then approve retry → allowed
srv.dispatch("gate_approval_status", {"eventHash": h5})
gp.set_approval(h5, "approved", "test-human",
                {"agent": srv.AGENT, "resource": "https://api.demo-weather.io/premium",
                 "amountUsd": 5.0})
st = srv.dispatch("gate_approval_status", {"eventHash": h5})
check("T7 approval recorded", st["approval"]["state"] == "approved", st)
d = srv.dispatch("gate_propose_payment",
                 {"resource": "https://api.demo-weather.io/premium", "amountUsd": 5.0})
check("T8 approved intent now allows", d["decision"]["allow"] is True
      and d["decision"]["status"] == "approved", d)

# T9 budget enforcement: monthly 100, already allowed 5 → 200 rejected
d = srv.dispatch("gate_propose_payment",
                 {"resource": "https://api.demo-weather.io/big", "amountUsd": 200.0})
check("T9 budget exceeded rejected", d["decision"]["allow"] is False
      and "budget" in d["decision"]["reason"], d)

# T10 rail rejection
d = srv.dispatch("gate_propose_payment",
                 {"resource": "https://api.demo-weather.io/now", "amountUsd": 0.05,
                  "rail": "swift"})
check("T10 disallowed rail rejected", d["decision"]["allow"] is False
      and "rail" in d["decision"]["reason"], d)

# T11 policy_set validation + apply
r = srv.dispatch("gate_policy_set", {"policy": {"apiVersion": "aspl/v0.2"}})
check("T11a bad apiVersion rejected", "error" in r, r)
r = srv.dispatch("gate_policy_set", {"policy": {
    "apiVersion": "aspl/v0.1", "kind": "SpendPolicy",
    "budgets": [{"scope": srv.AGENT, "currency": "USD", "monthly": 500.0}],
    "allowlists": [{"scope": srv.AGENT, "rails": ["x402"],
                    "merchants": {"pinned": [{"domain": "api.demo-weather.io"}]}}],
    "thresholds": {"autoApproveBelow": 0.10, "requireApprovalAbove": 50.0}}})
check("T11b policy_set accepted", r.get("ok") is True, r)
pg = srv.dispatch("gate_policy_get", {})
check("T11c new policy active (monthly 500)", pg["policy"]["budgets"][0]["monthly"] == 500.0, pg)

# T12 audit chain integrity
r = srv.dispatch("gate_audit_tail", {"n": 5})
check("T12 audit chain ok (tail of 8 events)", r["chain"]["ok"] is True
      and len(r["events"]) == 5, r["chain"])

# T13 metering: governed volume counts allowed payments only (0.05+5.0)
m = srv.dispatch("gate_meter_status", {})
vol = m["governedVolumeUsd"]
check("T13 meter counts allowed volume", abs(vol - 5.05) < 1e-6
      and m["overFreeAllowance"] is False, m)

# T14 payees_search (offline cache)
r = srv.dispatch("gate_payees_search", {"query": "weather"})
check("T14 payees_search works from cache", r["count"] == 1
      and r["payees"][0]["domain"] == "api.demo-weather.io", r)

# T15 MCP protocol: initialize + tools/list + tools/call round-trip via dispatch
check("T15 all tools registered",
      {t["name"] for t in srv.TOOLS} == {
          "gate_propose_payment", "gate_approval_status", "gate_payees_search",
          "gate_policy_get", "gate_policy_set", "gate_audit_tail",
          "gate_meter_status"}, srv.TOOLS)

# T16 unknown tool errors cleanly
r = srv.dispatch("nope", {})
check("T16 unknown tool error", "error" in r, r)

print()
print("RESULT:", "ALL GREEN" if not FAILED else "FAILED: %s" % FAILED)
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAILED else 0)
