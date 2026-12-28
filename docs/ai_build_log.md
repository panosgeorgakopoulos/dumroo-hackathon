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
