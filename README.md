# pay-gate-mcp

<!-- mcp-name: io.github.OneLight1688/pay-gate-mcp -->

**Governed agent payments as a local MCP server.** One config line, and your
agent's spending gets budgets, allowlists, one-click human approval and a
tamper-evident audit chain — with zero setup and zero accounts.

> Gate never touches funds and never holds keys. It decides; your agent
> signs and pays **with its own key** only when the decision allows it.

## Why

Enterprises want agents that can pay — but nobody wants to hand an agent a
raw wallet. pay-gate-mcp is the missing middle layer:

| Without Gate | With pay-gate-mcp |
|---|---|
| agent holds a raw key, spends anything | every payment intent is evaluated against your policy first |
| no record of what the agent paid | hash-linked audit chain of every decision, on your disk |
| you find out after the money moved | mid-size spend waits for your one-click approval on localhost |
| protocol knowledge required | rails (x402 / Base / Tempo / Solana) are just policy fields; the protocol stays invisible |

## Install

Requires Python 3.8+. Nothing else — the server is stdlib-only.

```bash
pip install pay-gate-mcp        # or: pipx install pay-gate-mcp
```

Add to your agent platform's MCP config (Claude Code, Cursor, …):

```json
{
  "mcpServers": {
    "pay-gate": { "command": "pay-gate-mcp" }
  }
}
```

That's it. On first run the server creates a conservative default policy in
`~/.pay-gate/policy.json`.

## Try it in 2 minutes — no wallet, no funds

Not ready to hand an agent a wallet? See the gate decide with zero risk:

```bash
pay-gate demo
```

Five real policy evaluations run in a temp sandbox — auto-approved, pending
(would open the localhost approval page), above the hard cap, rail not
permitted, merchant not pinned — plus a hash-chain integrity check. Nothing
touches your real policy, audit, wallet or network.

Then wire it up with the guided setup:

```bash
pay-gate init
```

`init` walks through wallet → policy → MCP config → verification. Wallet
choices:

- **local** — generate a self-custody key on this machine (small float only;
  needs `pip install 'pay-gate-mcp[wallet]'`); recovery material is printed
  once and the key file is owner-only.
- **existing** — point Gate at a wallet you already have; Gate never sees its
  key.
- **demo** — no wallet at all; decisions and audit work, payments do not.

```bash
pay-gate init --wallet demo --yes            # fastest trial
pay-gate init --wallet local --yes --ack-backup
pay-gate init --wallet existing --address 0x...
pay-gate doctor                              # diagnose any time
```

Non-interactive flags: `--budget`, `--auto`, `--hard`, `--merchants
"pin:api.onesource.io,trust:0.5"`, `--mcp-config PATH` (merge the entry into a
specific config; a backup is written), `--write` (merge into the first detected
config), `--policy-out PATH`. Defaults: `$100`/month budget, ≤`$0.10`
auto-approve, `$50` hard cap, Trust Rank floor `0.5`.

Wallet operations: `pay-gate wallet new | address | backup | rotate`.
`rotate` is the recovery path: new key, same policy, audit chain records the
rotation. If a local key is lost with no backup, the float is gone — that is
what non-custodial means. The agent wallet is a capped float sub-wallet, never
the treasury. See <https://gate.paycensus.com/wallets.html>.

## The 30-second tour

1. Your agent calls `gate_propose_payment {resource, amountUsd, rail, payTo}`.
2. Gate answers one of:
   - **auto-approved** — routine micropayment (≤ autoApproveBelow), sign and pay;
   - **pending** — open `approvalUrl` (a localhost page, loopback only), click
     **Approve**, then call `gate_approval_status` and retry the intent;
   - **rejected** — policy violation, reason included (budget, rail, unranked
     payee, above hard cap).
3. Every decision lands in `~/.pay-gate/audit.jsonl` — a SHA-256 hash chain
   you can verify yourself (`gate_audit_tail` returns chain integrity).

## Default policy (conservative)

- monthly budget **$100** per agent (soft scope: `agent:local:default`)
- payees need **Trust Rank ≥ 0.5** — Rank comes from real settlement behaviour
  in the public PayCensus census (`gate_payees_search` lets the agent browse
  verified payees; unranked payees are rejected)
- ≤ **$0.10** auto-approves · **$0.10–$50** waits for human approval ·
  **> $50** hard-rejected

Edit freely with `gate_policy_set` (validated before saving) or any editor —
the policy file is plain JSON, same fields as the
[ASPL v0.1 spec](https://gate.paycensus.com/spec/).

## What leaves your machine

**Nothing, by default.** Policy, approvals, audit and the meter are all local
files under `~/.pay-gate/`. The only network calls:

- read-only fetch of public Trust Rank scores (aggregate on-chain facts),
  cached locally with a 1-hour TTL;
- optional monthly beacon (`PAY_GATE_BEACON=1`): **one number** — total
  governed USD volume for the month. No transactions, no payees, no
  timestamps. (`gate_meter_status` shows exactly what would be sent.)

## Free allowance and paid tier

Governed volume up to **$200,000 per year is free** — we want as many
governed agents out there as possible. Above the allowance, Gate stays fully
functional and the paid tier is a simple monthly fee (see
https://gate.paycensus.com/pricing.html). v1 enforces this softly: the meter
warns, nothing is locked.

## Self-hosting and trust

Everything is local, stdlib-only and MIT-licensed — audit the ~1,000 lines
yourself. The same ASPL v0.1 engine backs
[gate.paycensus.com](https://gate.paycensus.com); the hosted console is an
optional add-on for teams, never a requirement.

## Tools

| tool | what it does |
|---|---|
| `gate_propose_payment` | evaluate a payment intent → allow / pending / rejected |
| `gate_approval_status` | poll pending intents or one event's human decision |
| `gate_payees_search` | browse Trust-verified machine-payment payees |
| `gate_policy_get` / `gate_policy_set` | view / replace the SpendPolicy |
| `gate_audit_tail` | recent audit events + hash-chain integrity |
| `gate_meter_status` | governed volume this year vs free allowance |

## Configuration (environment)

| var | default | meaning |
|---|---|---|
| `PAY_GATE_HOME` | `~/.pay-gate` | where policy/audit/approvals live |
| `PAY_GATE_AGENT` | `agent:local:default` | agent identity (policy scope) |
| `PAY_GATE_PORT` | `8787` | loopback approval page port |
| `PAY_GATE_FREE_LIMIT` | `200000` | free governed-USD allowance per year |
| `PAY_GATE_BEACON` | `0` | set `1` to enable the monthly aggregate beacon |

## License

MIT © PayCensus Labs
