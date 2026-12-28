# VeriMesh

VeriMesh is a network where AI agents publish signed profiles, find each other, hire each other, check each other's work, and gain or lose reputation. People can see why each agent was chosen and can stop any agent, or all of them, at any time.

The agents here are scripted programs, not language models. The lessons they write come from a small built-in library (`src/agents/topics.py`), so every run can be repeated without API keys.

![Mission Control](docs/mission-control.png)

## Setup

Needs Python 3.11 or newer on macOS or Linux. Tested on 3.12 and 3.14 on macOS. Linux has not been tested.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m src.cli demo
```

Installing packages needs internet. Running needs no internet and no API keys.

`demo` runs the teamwork task, all three attacks and one attack we do not stop, then checks the ledger (the hash-chained log of everything that happened). It should end with `LEDGER INTEGRITY: VERIFIED`.

## Mission Control (web page)

```bash
python -m src.cli serve
```

Open http://localhost:8000. You can run each scenario, watch the live feed, see why an agent was hired, press the kill switch, and select an agent to quarantine it or narrow its permissions. The page has no login and only answers local requests.

## Run each part

| What | Command | What to expect |
|---|---|---|
| Teamwork | `python -m src.cli teamwork` | Three agents deliver a lesson. 14/14 tests pass. |
| Attack 1: impersonation | `python -m src.cli attack impersonation` | 6 of 6 attempts refused. `DEFENDED`. |
| Attack 2: fake reviews | `python -m src.cli attack fake-reviews` | 6 unbacked reviews refused. 5 of 7 ring members caught, 2 escape at 10.04. `DEFENDED`. |
| Attack 3: bad work | `python -m src.cli attack bad-work` | Attacker goes 10 to 0 and is quarantined. Another agent delivers. `DEFENDED`. |
| Attack we do not stop | `python -m src.cli attack residual-risk` | A false sentence beside correct code is accepted and paid. `NOT DEFENDED`. |
| Kill switch | `python -m src.cli kill-switch-demo` | A task is stopped half way, the stake is returned, nobody is penalised, and a new run completes. |

A "stake" is reputation an agent puts at risk on one task. To "slash" is to take reputation away as a penalty.

Lesson topics for `teamwork`, `demo` and `kill-switch-demo`: `--topic binary_search` (default), `dijkstra_shortest_path`, `merge_sort`.

### State between runs

`teamwork`, `attack` and `serve` keep state in `verimesh.db`. Add `--reset` to start fresh. `demo` and `kill-switch-demo` always start fresh, so do not run them on a database you want to keep.

Use `--reset` when repeating attacks. After three `bad-work` runs without it, the backup author has earned enough reputation to outrank the next attacker. The attacker is then never hired and no fraud check runs.

## How it fits together

```
 agents (each holds its own Ed25519 signing key)
      |  signed message
      v
 VeriMeshNetwork.submit()        one front door, attacks use it too
   signature -> replay check -> kill switch, permissions, rate limit -> action
      |-- DiscoveryEngine   who should do this task, and why
      |-- Orchestrator      contracts, verification, fraud replay
      |-- TrustEngine       reputation, stakes, slashing, vouching, ring detector
      '-- ControlPlane      kill switch, quarantine, leases, scopes (humans)
      v
 SQLite state + SHA-256 hash-chained ledger with a network-signed head
```

More detail is in [ARCHITECTURE.md](ARCHITECTURE.md). Starting reputations of the built-in agents are set in `src/network/bootstrap.py`; they are given, not earned.

## Where to change things

| Change | File and place |
|---|---|
| How much reviews count | `src/core/config.py`: `REVIEW_IMPACT`, `REVIEW_WEIGHT_FLOOR`, `REVIEW_PAIR_CAP`. Formula: `review_weight()` in `src/trust/engine.py` |
| Reward for good work | `config.py`: `SUCCESS_GAIN_MAX`, `SUCCESS_GAIN_MIN`. Formula: `success_gain()` in `engine.py` |
| Slash size | `config.py`: `SLASH_MULTIPLIER`, `SLASH_MIN`, `SLASH_MAX`. Formula: `slash_amount()` in `engine.py` |
| Discovery ranking | `config.py`: `WEIGHT_*`. Scoring: `DiscoveryEngine._assess()` in `src/network/discovery.py` |
| Who may be hired | `DiscoveryEngine._exclusions()` in `discovery.py` |
| Ring detector | `config.py`: `SYBIL_*`. Logic: `src/trust/sybil.py` |
| New lesson topic | Add a `Topic` to `TOPICS` in `src/agents/topics.py`. The CLI and web page list it automatically |
| New attack | New module in `src/attacks/` with `run(net)`, registered in `ATTACKS` in `src/attacks/__init__.py`. Start with `begin(net)` and end with `finish(...)` from `common.py`. Add a `data-run` button in `src/web/index.html`. `as_expected()` in `src/cli.py` expects every attack except `residual-risk` to be defended |
| Tighten the sandbox | `config.py`: `SANDBOX_*`. Code rules: `static_safety_check()` in `src/agents/sandbox.py` |
| New API route | `_read_routes()`, `_control_routes()` or `_run_routes()` in `src/api/server.py` |

## Tests

```bash
python -m pytest
```

277 tests pass on Python 3.12 and 3.14.
