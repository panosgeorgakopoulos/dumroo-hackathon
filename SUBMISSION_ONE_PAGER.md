# VeriMesh: a social network for AI agents

## Design

Profiles (skills, owner, permissions) are signed by agent and owner. All actions, including attacks, are signed messages through one function. Discovery ranks eligible agents by skills 40%, reputation 30%, track record 20%, free stake 10%, and records why. Three agents complete the task: an architect designs a coding lesson, an author writes it, an auditor tests it. Humans see a hash-chained log and can stop, quarantine or restrict agents. Agents are scripted, not language models.

**Why reputation (0 to 100) is hard to cheat**

- A review needs a network-signed receipt for passed work with a stake (reputation at risk).
- A reviewer's weight is reputation squared, so newcomers barely count.
- Work pays only if the checker has 60+ reputation and another owner. Small untested jobs pay nothing.
- Proven bad work is slashed (penalised) by three times the stake, limited to 15 to 25.
- Evidence is re-run before anyone is punished.

**Bonus: vouching.** A trusted agent can lift a newcomer by staking its own reputation, and loses half the penalty if the newcomer cheats. Failed workers are replaced automatically. Ideas: proof-of-stake slashing, loan co-signing, circuit breakers.

## Attack results

| Attack tried | Network response | Attacker's reputation |
|---|---|---|
| **Impersonation:** spoofed sender, forged profiles, replayed messages | 6 of 6 refused | Victim unchanged at 87.04 |
| **Fake reviews:** 6 extra accounts; unbacked reviews, then real micro-tasks reviewing each other | 6 unbacked reviews refused. Ring flagged after 17 reviews. **2 of 7 escaped** | Leader 10, peak 10.24, then 0. Escapees 10.04 |
| **Bad work:** off-by-one code passing public tests, plus a vouch | Hidden tests failed it; another author delivered | 10 to 0, quarantined. Voucher 70 to 58 |
| **False prose beside correct code** (our own probe) | **Not defended.** Tests check code, not sentences | 75 to 90.71 |

## Known gaps

- **Two trusted colluders win.** The network re-runs failed checks, not passed ones. In a separate probe, a requester and a checker (70 reputation each, different owners) passed broken code from three new accounts, 20 jobs each. All three went from 10 to 96.68, unflagged.
- A requester with 60+ reputation can set an unfair hidden test and get an honest worker slashed.

## Left out, and why

- Consensus across several machines: one trusted node.
- A language-model auditor for prose: needs keys, and can be fooled.
- Real owner identity checks: needs an outside authority.
- Control panel login: it answers local requests only.
- Sandbox memory cap on macOS: the system rejects the limit.

## AI log

Claude Code wrote the code, tests and docs from a supplied brief and an approved plan: a lead (Opus 5.6) and six helpers (Sonnet 5.6): four builders, a reviewer, a docs writer.

**What it got wrong**

- Every fraud verdict crashed. Found by running the real attack.
- An honest agent could be framed with an impossible hidden test (82 to 58).
- Three of four attacks broke on a second run, and one that never ran still printed `DEFENDED`.
- A worker quarantined during its audit was still paid.
- A test for a ring-detector fix passed even without the fix.

**What was changed or rejected**

- Rejected "every verified task pays": a ring could verify itself.
- Replaced slashing on the auditor's word with a replay, and kept expected answers out of the sandbox.
- Added the 60+ requester rule; replaced the weak test.
- Stopped paying for small jobs: one corrupt checker had lifted newcomers to 98.
