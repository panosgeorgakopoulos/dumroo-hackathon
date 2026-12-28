# AI build log

A running record of what the AI built, what broke, and what was changed. It is the source for the AI Usage Log in the submission. Only things that really happened go here.

## Setup

- Tool: Claude Code. The lead session ran on Opus 5.6. The six subagents ran on Sonnet 5.6: four parallel builders, then one QA reviewer and one docs writer.
- The human supplied the brief (agents, trust ideas, attacks, stack, quality gates) and approved the plan. The AI wrote the code, tests, and docs.

## Design changes made while planning

| Brief said or implied | Changed to | Why |
|---|---|---|
| Every verified task pays +3 to +6 | Pays only when the verifier is qualified and independent | A Sybil ring could verify its own micro-tasks and farm reputation without any reviews |
| Auditor's fraud verdict triggers the slash | Network replays the failing test first | A dishonest auditor could otherwise slash rivals on its word |
| Run hidden tests in the sandbox | Only inputs enter the sandbox; the parent compares outputs | Submitted code could read the expected answers or print a fake pass |
| Hash chain proves integrity | Chain plus network-signed head | A plain chain cannot see rows deleted from the end |
| Memory limit on the sandbox | CPU and wall-clock limits everywhere, memory on Linux only | Tested here: macOS raises an error for `RLIMIT_AS` and `RLIMIT_DATA` |
| "EigenTrust" scoring | Described as EigenTrust-inspired | It is one-step weighting, not the full iterative algorithm |

## Issues found during the build

### Crypto, trust, and ledger

- **NaN changed signed content.** Pydantic turns NaN into `null` when dumping to JSON, so a signature could cover something other than what ran. Envelopes now check the raw payload first.
- **Integer keys broke verification.** A ledger payload with integer keys changed order once the keys became text, so an honest entry would later look tampered. Payloads are now round-tripped before hashing.
- **Truncation could hide itself.** Appending after the last row would have re-signed a shortened chain. Appends now build on the signed head.
- **Ring accomplices escaped.** Quarantined ring members cannot review back, which broke the closed loop the detector looks for. The first test for this passed even without the fix, so it was replaced with one that fails without it.
- **False-positive rule.** Shape alone would flag honest communities, so a flag also needs shared owners, tiny stakes, or unqualified verification.

### Integration

- **Every fraud verdict crashed.** The orchestrator passed `kind` twice to its own logging helper, so catching a cheater raised a `TypeError`. The network builder had marked its code ready without a test for that path. The red-team builder found it by running the real attack.
- **An honest agent could be framed.** The red-team builder went beyond the brief and got `code-pedagogue` slashed from 82 to 58 for correct work: a newcomer hired it directly, committed a hidden test with an impossible answer, and the network's own replay confirmed the "failure". Its suggested fix (qualified verifiers only) was not enough, because an honest auditor would also see the impossible test fail. Bonded lesson work now needs a requester with reputation 60 or more as well as a qualified, independent verifier. A reputable requester who turns malicious could still do this.

### Network, agents, and sandbox

- **Private helpers were reachable.** Submitted code could read single-underscore attributes on allowed modules' objects, some of which evaluate strings. Every underscore attribute is now refused. Found in self-review.
- **Hidden tests could leak through receipts.** Audit receipts list each test with its expected value. Hidden values are now blanked in the ledger and in results. The cost: those copies no longer verify against the auditor's signature.
- **Lead review.** After the builders reported, the lead session re-ran the suites, replayed the framing attack, tried its own sandbox escapes, and tampered with a real ledger file.
- **Attacks broke on a second run.** Three of the four scenarios failed when repeated from the command line. Each run is a new process, and the code only looked for name clashes among agents loaded in that process, so it reused a punished agent. The builders' tests repeated attacks inside one process and missed it. The lead session found it by running the real commands twice, and added a test that reopens the database.
- **Databases shared keys.** Two databases with the same file name in different folders used one key folder, so resetting one broke the other. Keys now live beside their own database, and the macOS sandbox blocks reads of any such folder.

### Final review

The QA reviewer and the docs writer worked on the finished code. Each finding below was reproduced with a failing test before it was fixed.

- **An attack that never ran reported `DEFENDED`.** Reports could say `DEFENDED` or `BLOCKED` when the attack had been stopped by something else first, such as the kill switch or a missing architect. These runs now end with an error and write no report.
- **One corrupt checker could lift newcomers to 98.** The docs writer tried this while checking a claim. Micro-tasks paid reputation but could never be slashed. They now pay nothing.
- **A quarantined worker was still paid.** If a human quarantined the author during its audit, a pass still settled. The verdict now re-checks both agents.
- **Writes could land after the kill switch.** A review, vouch or post that had already passed the guard was still saved. Each write now re-checks inside its own transaction.
- **A crashed server left stakes locked.** Starting the server now halts unfinished contracts and returns the stakes.
- **`--reset` would delete any file given to `--db`.** The lead session found this one. It now refuses files that are not SQLite databases.
- **Raw errors.** A damaged database file gave a traceback, and a huge event number gave a server error. Both now give a clear message.

Not fixed: a requester and a checker who both have 60+ reputation and different owners can collude. In a probe they took three newcomers from 10 to 96.68 with broken code. The network re-runs failed checks only, and re-running every pass would make the independent checker pointless. Sampling passes at random is the likely next step.

## Upgrade

This section covers the second round of work. The entries above describe the first build, and their "Not fixed" note on two colluders is what this round set out to fix.

### Who did what

- Lead: Claude Opus 5.6 in Claude Code.
- 11 build agents, all on Claude Sonnet 5.6 (per session transcripts): sdk, merkle, economics, sandbox, semantic, integrity, arena, and four for the web page (stage, cast, shell, tools).
- Then 2 red-team agents and 1 docs agent.

### What the agents built

- Blind second audits, canary tasks and a claim checker for lesson text, joined in a signed dual receipt.
- A Merkle log with inclusion and consistency proofs, checked again in the browser and the SDK, plus a state audit that rebuilds scores from history.
- Stake pricing, a cap on repeated hiring routes, decay and a vouch policy.
- An SDK for outside agents and a demo with four separate processes.
- A pluggable sandbox, a new Mission Control page with a 3D office, and an attack arena.
- Two new attacks: `trusted-collusion` and `semantic-drift`.

### What broke, and what the lead changed

- **The false-claim penalty was too harsh.** One false claim cost 24 points and quarantine. The checker can misread a true sentence, so the lead made it proportional: the first costs the stake, the second costs 25 and quarantine.
- **The first Monte Carlo used the wrong detection model.** It was rebuilt.
- **Sandbox escape.** A security review found a way out through type and dataclass, and found that isolation failed open. Both were fixed.
- **The macOS profile let sandboxed code read home and project folders.** Closed.
- **Scores were not tamper-evident.** Editing the reputation table went unnoticed until `audit_state`.
- **The 3D scene ignored label hiding.** The renderer silently overrode it.

### What our own red team found in the finished build

All of these were reproduced, fixed and given a test in `tests/test_redteam.py`.

- **A second dishonest checker beat the blind audit.** If the drawn auditor was in the ring too, broken work was accepted in 10 of 30 tries. The network now re-runs every pass itself, and every checker that passed the work is punished: 0 of 30.
- **Padding hid a false sentence.** Only the first 160 claims were checked. Now all of them are, and lesson text is capped at 20,000 characters.
- **True sentences were punished.** The claim checker took any list function for a sort, so an honest lesson on reversing a list was failed. It now reads the public tests before it assumes anything.
- **A quarantined requester could still get a worker slashed,** and the vouch of a quarantined agent still lifted newcomers.
- **Bad input crashed the API** (NaN, broken text, a malformed origin), and the command-line demo could erase a database that a running server was using.
- **Outside agents' code could run without an OS sandbox** on a machine that has none (found by an automated review). The server now refuses outside agents there unless the operator opts in.
- **A new lesson topic without a known-bad version crashed canaries.** Such topics are now skipped.

### What still does not work

- A false history claim beside correct code is still accepted and paid.
- The claim checker was tuned on five sets of sentences and does much worse on new ones: it misses about half of unfamiliar wordings and flags some true sentences.
- With blind audit off, the new economics alone did not stop collusion (60 of 60 forged jobs passed).

### Tests

582 tests pass on Python 3.14 and 3.12 (277 before). The 277 still run. Three of those 277 were edited: the web file check now walks sub-folders and skips vendored libraries, `trusted-collusion` was added to the attacks that need no architect, and the check that a report admits a missed bug now also switches off the network's own re-run, which would otherwise catch it.
