# pay-gate init — onboarding wizard specification (v0.1, draft)

Status: **draft for review — not implemented.** This document specifies the guided
onboarding flow that takes a team from "we want governed agent payments" to a
working, policy-gated agent in one session, **without Gate ever holding keys or
funds**.

Companion page (public explanation of the wallet model):
<https://gate.paycensus.com/wallets.html>

---

## 1. Problem

Gate is installable in minutes by someone who already has a funded wallet and an
MCP client. Most pilot teams do not. The gap is operational, not technical:

1. the agent has no wallet, and nobody knows how to create one safely;
2. nobody knows how much to put in it, or where to get the address funded;
3. nobody knows what a spend policy should contain;
4. the MCP config entry is a small but real stumbling block.

Each gap is a drop-off point. The wizard closes them in one guided session while
keeping the wallet in the customer's hands.

## 2. Product principles (hard constraints)

- **No custody, ever.** The wizard automates *operations*, not ownership. Gate
  never stores key material for a wallet it does not own, never escrows funds,
  and offers no recovery service.
- **The wallet always belongs to the user** — a local key on their machine, or a
  wallet inside their own vendor account (CDP / Turnkey / Privy).
- **Float, not treasury.** The agent wallet is sized to its budget. The wizard
  warns when a balance exceeds a sane multiple of the monthly cap.
- **Local-first, zero telemetry.** No analytics, no phone-home, no account.
  Everything runs on the user's machine.
- **Signer-agnostic.** The gate engine does not care who signs; the wizard's job
  is to wire a signer, not to become one.

## 3. Command surface

```
pay-gate init [options]          guided setup (interactive by default)
pay-gate init --verify           dry-run evaluate + audit check on an existing setup
pay-gate wallet new              create an agent wallet (backend per config)
pay-gate wallet address          print the configured agent address
pay-gate wallet backup           print/export recovery material once, with ack
pay-gate rotate                  create a new key for the same agent + policy
pay-gate doctor                  diagnose env, config, policy, audit chain
```

Non-interactive flags (CI / scripted provisioning):

```
--wallet local|cdp|turnkey|privy|existing
--address 0x...            (with --wallet existing)
--budget 200               monthly cap in USD
--per-tx 20                per-transaction cap
--float 200                target float to fund
--approve-above 20         human-approval threshold
--merchants pin:onesource.io,trust:0.5
--policy-out PATH          default ~/.pay-gate/policy.json
--mcp-config PATH          detect if omitted; --write to apply with backup
--yes                      skip prompts (still requires --ack-backup for local keys)
--ack-backup               explicit confirmation that recovery material was saved
```

## 4. Flow

### Step 0 — Detect

- Python version, existing `~/.pay-gate/` state (do not overwrite silently;
  offer upgrade/migrate).
- Known MCP client configs: Claude Desktop, Claude Code, Cursor, Windsurf,
  generic `mcp.json`.
- Existing signer hints: env vars, wallet address flags.

### Step 1 — Choose wallet backend

| Backend | What happens | Key material | Recovery |
|---|---|---|---|
| `local` (default) | Derive a key on this machine, write `~/.pay-gate/agent.key` (0600), print recovery material once | On user's disk | User's backup |
| `cdp` / `turnkey` / `privy` | OAuth/API-key handshake with the user's own vendor account; provision an agent sub-wallet there | Stays with vendor | Vendor's process |
| `existing` | Record the address only; signing remains in the user's system | User's system | User's system |

Vendor mode stores only `{backend, address, provider_ref}` in
`~/.pay-gate/wallet.json`. **No secret material is written locally.**

### Step 2 — Fund the float

- Print address, chain, and a QR payload.
- Suggested float = monthly budget (default), with an explicit warning if the
  entered budget exceeds the per-tx cap × expected daily transactions.
- Optionally poll the RPC for balance; never block on it.
- Refuse to continue in `--strict` mode if balance > 3 × monthly budget.

### Step 3 — Write the policy

Ask a short set of questions and generate an ASPL v0.1 policy file:

1. monthly budget (required)
2. per-transaction cap (default: 10% of monthly)
3. approval threshold (default: same as per-tx cap; `0` = approve everything
   above auto-approve)
4. merchant rules: pin known merchants, and/or set a Trust Rank floor
5. rails: x402 / others as policy fields (default: x402)

Show the generated file, print a one-line summary, and write atomically.

### Step 4 — Wire the MCP client

- Detect client configs; show the exact JSON snippet.
- `--write` merges the `pay-gate` server entry into the chosen config after
  creating a timestamped backup; never clobber unrelated keys.
- Print the client-specific restart instruction.

### Step 5 — Verify

- Run a local dry-run evaluation against the generated policy (no network).
- Verify the audit chain file is writable and hash-valid.
- Print next steps: how to fund, how to test a real payment, how to read the
  audit log.

## 5. Security requirements

- Key file mode `0600`; refuse to run if the file is group/world readable.
- Recovery material is printed **exactly once**, never written to logs, shell
  history, or any network destination. Require a typed confirmation
  (`I have saved it`) before proceeding; `--yes` alone is not sufficient for
  `local`.
- Optional passphrase encryption of `agent.key` (extra: `pay-gate-mcp[crypto]`);
  without the extra, the raw key file is the only form, and the wizard says so.
- No key material in `wallet.json`, policy, audit, or MCP configs.
- No telemetry. Network calls limited to: the user's chosen RPC (balance check,
  optional) and the vendor API in vendor mode.
- `pay-gate doctor` must redact secrets by default.

## 6. Recovery semantics

- **Local key lost, no backup:** the float is lost. This is stated before key
  creation and again at funding. `pay-gate rotate` is the recovery path for the
  *agent*: new key, re-fund, same policy; the audit chain records the signer
  rotation.
- **Local key lost, backup exists:** restore on a clean machine, verify the
  address, resume.
- **Vendor wallet:** follow the vendor's recovery; Gate is unaffected.
- **Compromise:** `pay-gate rotate` immediately, sweep remaining balance, tighten
  the policy. Audit chain provides the forensic trail.

## 7. Out of scope (v0.1)

- Custody, escrow, key recovery service, insurance.
- Fiat on/off-ramp, KYC, card issuance, treasury management.
- A hosted web wizard (CLI first; a web flow can reuse the same steps later).
- Multi-agent fleet provisioning (one agent per init run; fleet tooling later).

## 8. Acceptance criteria

1. Fresh machine → `pip install pay-gate-mcp` → `pay-gate init --yes --ack-backup`
   → MCP config written → `gate_evaluate` works with the generated wallet →
   audit entry written.
2. Vendor mode: wallet created in the user's vendor account; no secret material
   on disk; evaluation works against the vendor address.
3. Loss simulation: delete the local key → `pay-gate rotate` → same policy file
   evaluates correctly; audit chain shows the rotation.
4. Secret hygiene test: grep logs, configs, shell history and network captures
   for key material → zero hits.
5. `pay-gate doctor` on a broken setup identifies the failing component with a
   fix hint.

## 9. Open questions

- Should `local` mode default to a passphrase-encrypted key when the `crypto`
  extra is installed? (Leaning yes, with a documented fallback.)
- Which vendor integration ships first? (CDP has the deepest x402 alignment;
  Turnkey has the strongest enterprise recovery story.)
- Does the wizard generate a starter MCP client config for agents that expect
  an `x402` payment tool rather than raw signing? (Depends on the client's tool
  model; defer until the first integration.)
