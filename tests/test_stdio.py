# -*- coding: utf-8 -*-
"""MCP stdio transport round-trip: spawn the server as a subprocess, speak
JSON-RPC 2.0 over stdin/stdout like a real MCP client. Run after
test_smoke.py: python tests/test_stdio.py"""
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.join(os.path.dirname(__file__), "..")
TMP = tempfile.mkdtemp(prefix="paygate_stdio_")
env = dict(os.environ)
env["PAY_GATE_HOME"] = TMP

p = subprocess.Popen([sys.executable, "-m", "paygate.server"],
                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                     env=env, cwd=ROOT)


def send(o):
    p.stdin.write((json.dumps(o) + "\n").encode())
    p.stdin.flush()
    return json.loads(p.stdout.readline().decode())


r = send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
assert r["result"]["serverInfo"]["name"] == "pay-gate-mcp", r
print("PASS initialize ->", r["result"]["serverInfo"])

r = send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
assert len(r["result"]["tools"]) == 7, r
print("PASS tools/list ->", len(r["result"]["tools"]), "tools")

r = send({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
          "params": {"name": "gate_meter_status", "arguments": {}}})
res = json.loads(r["result"]["content"][0]["text"])
assert res["governedVolumeUsd"] == 0.0 and res["freeAllowanceUsd"] == 200000.0, res
print("PASS tools/call gate_meter_status ->", res["governedVolumeUsd"])

r = send({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
          "params": {"name": "gate_propose_payment",
                     "arguments": {"resource": "https://unknown.example.io/x",
                                   "amountUsd": 0.05}}})
res = json.loads(r["result"]["content"][0]["text"])
assert res["decision"]["allow"] is False, res  # unranked payee, default policy
print("PASS tools/call gate_propose_payment -> rejected (no trust data)")

r = send({"jsonrpc": "2.0", "id": 5, "method": "bogus/method"})
assert r["error"]["code"] == -32601, r
print("PASS unknown method -> -32601")

p.terminate()
print("RESULT: ALL GREEN")
sys.exit(0)
