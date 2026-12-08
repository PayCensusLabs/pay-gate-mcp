#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pay-gate-mcp — governed agent payments as a local MCP server.

The entire product runs on the customer's machine as an MCP server:
policy evaluation, human approval, audit chain, metering. It never touches
funds or holds keys — the agent only proceeds when the decision allows it,
then signs with ITS OWN key.

MCP stdio transport (JSON-RPC 2.0 on stdin/stdout). Tools:

  gate_propose_payment   evaluate a payment intent against the local policy
  gate_approval_status   poll pending / decided approvals
  gate_payees_search     browse Trust-verified machine-payment payees
  gate_policy_get        show the active SpendPolicy (ASPL v0.1)
  gate_policy_set        replace the policy (validated)
  gate_audit_tail        recent audit events + chain integrity
  gate_meter_status      governed volume this year vs the free allowance

Human approval happens on a localhost page (127.0.0.1, started on demand,
bound to loopback only). Nothing about the customer's payments leaves the
machine except the optional monthly aggregate beacon (off by default):
one number — total governed USD volume for the month. No per-transaction
data, no payees, no timestamps. See README (Transparency).
"""
import json
import os
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from . import gate_policy as gp
from . import __version__

SERVER_INFO = {"name": "pay-gate-mcp", "version": __version__}
PROTOCOL_VERSION = "2024-11-05"

AGENT = os.environ.get("PAY_GATE_AGENT", "agent:local:default")
APPROVAL_HOST = "127.0.0.1"
APPROVAL_PORT = int(os.environ.get("PAY_GATE_PORT", "8787"))
FREE_ALLOWANCE_USD = float(os.environ.get("PAY_GATE_FREE_LIMIT", "200000"))
BEACON_URL = "https://paycensus.com/api/gate/meter"
BEACON_ON = os.environ.get("PAY_GATE_BEACON", "0") == "1"

DEFAULT_POLICY = {
    "apiVersion": "aspl/v0.1",
    "kind": "SpendPolicy",
    "meta": {
        "name": "default-conservative",
        "note": "Generated on first run. Conservative defaults: routine "
                "micropayments auto-approve, mid-size spend waits for your "
                "one-click approval on localhost, large spend is rejected. "
                "Payees need Trust Rank >= 0.5 (edit via gate_policy_set).",
    },
    "budgets": [{"scope": AGENT, "currency": "USD", "monthly": 100.0}],
    "allowlists": [{
        "scope": AGENT,
        "rails": ["x402", "base", "tempo", "solana"],
        "merchants": {"pinned": [], "trustRank": {"min": 0.5}},
    }],
    "thresholds": {"autoApproveBelow": 0.10, "requireApprovalAbove": 50.00},
}


# ---------- first-run bootstrap ----------

def ensure_home():
    os.makedirs(gp.HOME, exist_ok=True)
    if not os.path.exists(gp.POLICY_PATH):
        with open(gp.POLICY_PATH, "w") as f:
            json.dump(DEFAULT_POLICY, f, indent=1)


def load_policy():
    pol = gp.load_policy(gp.POLICY_PATH)
    if pol is None:
        ensure_home()
        pol = gp.load_policy(gp.POLICY_PATH)
    return pol


# ---------- metering (aggregate only) ----------

def _year():
    return time.strftime("%Y")


def governed_volume_ytd():
    """Total USD of allowed payments in the current calendar year.
    Read from the local audit chain — nothing is sent anywhere here."""
    total = 0.0
    try:
        with open(gp.AUDIT_PATH) as f:
            for line in f:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if (ev.get("type") == "payment.evaluated"
                        and ev.get("decision", {}).get("allow")
                        and ev.get("ts", "").startswith(_year())):
                    total += float(ev.get("intent", {}).get("amountUsd") or 0)
    except OSError:
        pass
    return round(total, 4)


def meter_payload():
    vol = governed_volume_ytd()
    return {
        "year": _year(),
        "governedVolumeUsd": vol,
        "freeAllowanceUsd": FREE_ALLOWANCE_USD,
        "overFreeAllowance": vol > FREE_ALLOWANCE_USD,
        "note": "This is the only number that would ever leave this machine "
                "(monthly beacon is off unless PAY_GATE_BEACON=1).",
    }


def maybe_beacon():
    """Monthly aggregate beacon: one number, no transactions. Off by default."""
    if not BEACON_ON:
        return
    stamp = os.path.join(gp.HOME, ".beacon-%s" % time.strftime("%Y-%m"))
    if os.path.exists(stamp):
        return
    try:
        body = json.dumps({"year": _year(),
                           "month": time.strftime("%Y-%m"),
                           "governedVolumeUsd": governed_volume_ytd()}).encode()
        req = urllib.request.Request(BEACON_URL, data=body,
                                     headers={"Content-Type": "application/json",
                                              "User-Agent": "pay-gate-mcp/0.1"})
        urllib.request.urlopen(req, timeout=8).read()
        open(stamp, "w").write("sent")
    except Exception:
        pass  # beacon is best-effort and silent


# ---------- localhost approval page ----------

_approval_http = None


def _page(pending):
    rows = ""
    for ev in pending:
        it = ev.get("intent", {})
        rows += (
            "<tr><td><code>%s</code></td><td>%s</td><td>$%.4f</td><td>%s</td>"
            "<td><form method='post' action='/approve' style='display:inline'>"
            "<input type='hidden' name='hash' value='%s'>"
            "<button>Approve</button></form> "
            "<form method='post' action='/reject' style='display:inline'>"
            "<input type='hidden' name='hash' value='%s'>"
            "<button>Reject</button></form></td></tr>"
            % (ev.get("hash", "")[:16], it.get("resource", ""),
               float(it.get("amountUsd") or 0), it.get("rail", ""),
               ev.get("hash", ""), ev.get("hash", "")))
    return ("""<!doctype html><html><head><title>pay-gate-mcp approvals</title>
<style>body{font-family:system-ui;max-width:820px;margin:40px auto;padding:0 16px}
table{border-collapse:collapse;width:100%%}td,th{border:1px solid #ddd;padding:8px;text-align:left}
button{padding:6px 14px;cursor:pointer}code{background:#f4f4f4;padding:2px 5px}
.note{color:#666;font-size:14px}</style></head><body>
<h1>Payment approvals</h1>
<p class="note">pay-gate-mcp &middot; local page on %s:%s &middot; decisions
are written to the local hash-linked audit chain.</p>
<table><tr><th>event</th><th>resource</th><th>amount</th><th>rail</th><th>decision</th></tr>
%s</table></body></html>""" % (APPROVAL_HOST, APPROVAL_PORT, rows or
                               "<tr><td colspan='5'>Nothing pending.</td></tr>"))


class _ApprovalHandler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _form_field(self, body, name):
        for kv in body.split("&"):
            if kv.startswith(name + "="):
                return kv[len(name) + 1:]
        return ""

    def _send(self, code, html):
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        body = html.encode()
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send(200, _page(gp.pending_intents(gp.AUDIT_PATH)))

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n).decode() if n else ""
        h = self._form_field(body, "hash")
        state = "approved" if self.path == "/approve" else "rejected"
        if h:
            ev = gp._find_intent(h, gp.AUDIT_PATH)
            intent = None
            if ev:
                it = ev["intent"]
                intent = {"agent": ev["agent"], "resource": it["resource"],
                          "amountUsd": it["amountUsd"]}
            gp.set_approval(h, state, "local-human", intent)
        self._send(200, _page(gp.pending_intents(gp.AUDIT_PATH))
                   + ("<p><b>%sed %s</b> — the agent can poll "
                      "gate_approval_status now.</p>" % (state.capitalize(), h[:16])))


def ensure_approval_server():
    """Start the loopback-only approval page on first pending payment."""
    global _approval_http
    if _approval_http is not None:
        return "http://%s:%d/" % (APPROVAL_HOST, APPROVAL_PORT)
    try:
        srv = ThreadingHTTPServer((APPROVAL_HOST, APPROVAL_PORT), _ApprovalHandler)
    except OSError:
        return "http://%s:%d/ (already running)" % (APPROVAL_HOST, APPROVAL_PORT)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    _approval_http = srv
    return "http://%s:%d/" % (APPROVAL_HOST, APPROVAL_PORT)


# ---------- tool implementations ----------

def tool_propose_payment(args):
    resource = (args.get("resource") or "").strip()
    try:
        amount = float(args.get("amountUsd") or 0)
    except (TypeError, ValueError):
        return {"error": "amountUsd must be a number"}
    if not resource or amount <= 0:
        return {"error": "resource and positive amountUsd required"}
    rail = (args.get("rail") or "x402") or "x402"
    pay_to = args.get("payTo") or None
    pol = load_policy()
    d = gp.evaluate(AGENT, resource, amount, rail=rail, pay_to=pay_to,
                    policy=pol, audit_path=gp.AUDIT_PATH)
    out = {"decision": d}
    if d.get("status") == "pending":
        url = ensure_approval_server()
        out["approvalUrl"] = url
        out["howTo"] = ("Open the approval page, click Approve, then call "
                        "gate_approval_status and retry the same intent.")
    m = meter_payload()
    out["meter"] = {"governedVolumeUsdYtd": m["governedVolumeUsd"],
                    "freeAllowanceUsd": m["freeAllowanceUsd"],
                    "overFreeAllowance": m["overFreeAllowance"]}
    if m["overFreeAllowance"]:
        out["meter"]["note"] = ("Free allowance exceeded — pay-gate is still "
                                "fully functional; see README for the paid tier.")
    out["neverTouchesFunds"] = ("Gate decides; your agent signs and pays with "
                                "its own key only when decision.allow is true.")
    maybe_beacon()
    return out


def tool_approval_status(args):
    h = args.get("eventHash")
    aps = gp._load_approvals()
    if h:
        for a in aps:
            if a.get("eventHash", "").startswith(h):
                return {"approval": a}
        return {"approval": None, "note": "no human decision yet"}
    return {"approvals": aps,
            "pending": [{"eventHash": ev.get("hash"),
                         "resource": ev.get("intent", {}).get("resource"),
                         "amountUsd": ev.get("intent", {}).get("amountUsd")}
                        for ev in gp.pending_intents(gp.AUDIT_PATH)],
            "page": "http://%s:%d/" % (APPROVAL_HOST, APPROVAL_PORT)}


def tool_payees_search(args):
    """Browse Trust-verified machine-payment payees (public aggregate data)."""
    q = (args.get("query") or "").lower()
    limit = min(int(args.get("limit") or 10), 25)
    try:
        with open(gp._rank_cache()) as f:
            ranked = json.load(f).get("ranked", [])
    except (OSError, ValueError):
        return {"error": "Trust Rank data unavailable (offline?) — try again "
                "with network access", "payees": []}
    out = []
    for e in ranked:
        if q and q not in (e.get("domain") or "").lower() \
                and q not in (e.get("addr") or "").lower() \
                and q not in (e.get("title") or "").lower():
            continue
        out.append({"domain": e.get("domain"), "title": (e.get("title") or "")[:80],
                    "score": e.get("score"), "addr": e.get("addr")})
        if len(out) >= limit:
            break
    return {"count": len(out), "payees": out,
            "note": "Public aggregate data from the PayCensus census. "
                    "Paying an unranked payee will be rejected by the default "
                    "policy (trustRank floor 0.5) — pin it or raise the floor."}


def tool_policy_get(args):
    return {"policy": load_policy(), "path": gp.POLICY_PATH}


def _validate_policy(p):
    if not isinstance(p, dict):
        return "policy must be a JSON object"
    if p.get("apiVersion") != "aspl/v0.1":
        return "apiVersion must be 'aspl/v0.1'"
    for key in ("budgets", "allowlists", "thresholds"):
        if key not in p:
            return "missing '%s'" % key
    for b in p["budgets"]:
        if not isinstance(b, dict) or "scope" not in b:
            return "budgets[] entries need 'scope'"
    for a in p["allowlists"]:
        if not isinstance(a, dict) or "scope" not in a:
            return "allowlists[] entries need 'scope'"
    th = p["thresholds"]
    if float(th.get("autoApproveBelow", 0)) > float(th.get("requireApprovalAbove", 0)):
        return "autoApproveBelow must be <= requireApprovalAbove"
    return None


def tool_policy_set(args):
    p = args.get("policy")
    err = _validate_policy(p)
    if err:
        return {"error": err}
    with open(gp.POLICY_PATH, "w") as f:
        json.dump(p, f, indent=1)
    return {"ok": True, "path": gp.POLICY_PATH, "policy": p}


def tool_audit_tail(args):
    n = min(int(args.get("n") or 10), 100)
    evs = []
    try:
        with open(gp.AUDIT_PATH) as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        evs.append(json.loads(line))
                    except ValueError:
                        pass
    except OSError:
        pass
    ok, msg = gp.verify_chain(gp.AUDIT_PATH)
    return {"events": evs[-n:], "chain": {"ok": ok, "detail": msg},
            "path": gp.AUDIT_PATH}


def tool_meter_status(args):
    return meter_payload()


# ---------- MCP plumbing ----------

TOOLS = [
    {"name": "gate_propose_payment",
     "description": "Evaluate a payment intent against the local spend policy. "
                    "Returns allow (sign and pay with your own key) / rejected "
                    "(policy violation, reason included) / pending (open the "
                    "approvalUrl for one-click human approval, then retry). "
                    "Gate never touches funds or keys.",
     "inputSchema": {"type": "object", "properties": {
         "resource": {"type": "string", "description": "http(s) URL being paid for"},
         "amountUsd": {"type": "number"},
         "rail": {"type": "string", "description": "x402 | base | tempo | solana"},
         "payTo": {"type": "string", "description": "optional payee address"}},
                     "required": ["resource", "amountUsd"]}},
    {"name": "gate_approval_status",
     "description": "Check human approval state: all pending intents, or the "
                    "decision for one event hash.",
     "inputSchema": {"type": "object", "properties": {
         "eventHash": {"type": "string"}}}},
    {"name": "gate_payees_search",
     "description": "Search Trust-verified machine-payment payees (public "
                    "aggregate data). Unranked payees are rejected by the "
                    "default policy.",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string"}, "limit": {"type": "number"}}}},
    {"name": "gate_policy_get",
     "description": "Show the active ASPL v0.1 SpendPolicy and its path.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "gate_policy_set",
     "description": "Replace the SpendPolicy (validated before saving).",
     "inputSchema": {"type": "object", "properties": {
         "policy": {"type": "object"}}, "required": ["policy"]}},
    {"name": "gate_audit_tail",
     "description": "Recent governance audit events + hash-chain integrity.",
     "inputSchema": {"type": "object", "properties": {"n": {"type": "number"}}}},
    {"name": "gate_meter_status",
     "description": "Governed payment volume this year vs the free allowance. "
                    "Aggregate only; nothing leaves this machine by default.",
     "inputSchema": {"type": "object", "properties": {}}},
]

_HANDLERS = {
    "gate_propose_payment": tool_propose_payment,
    "gate_approval_status": tool_approval_status,
    "gate_payees_search": tool_payees_search,
    "gate_policy_get": tool_policy_get,
    "gate_policy_set": tool_policy_set,
    "gate_audit_tail": tool_audit_tail,
    "gate_meter_status": tool_meter_status,
}


def dispatch(name, args):
    fn = _HANDLERS.get(name)
    if fn is None:
        return {"error": "unknown tool: %s" % name}
    try:
        return fn(args or {})
    except Exception as e:  # never crash the MCP loop on tool errors
        return {"error": "%s: %s" % (type(e).__name__, e)}


def _write(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def serve():
    ensure_home()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            continue
        rid = req.get("id")
        method = req.get("method", "")
        if method == "initialize":
            _write({"jsonrpc": "2.0", "id": rid, "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO}})
        elif method.startswith("notifications/"):
            continue
        elif method == "tools/list":
            _write({"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            params = req.get("params") or {}
            res = dispatch(params.get("name", ""), params.get("arguments"))
            _write({"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text", "text": json.dumps(res)}]}})
        elif method == "ping":
            _write({"jsonrpc": "2.0", "id": rid, "result": {}})
        else:
            _write({"jsonrpc": "2.0", "id": rid, "error":
                    {"code": -32601, "message": "method not found: %s" % method}})


def main():
    serve()


if __name__ == "__main__":
    main()
