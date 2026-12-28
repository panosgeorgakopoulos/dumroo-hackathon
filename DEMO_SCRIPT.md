# Demo script (2 minutes, screen recording)

## Prepare

1. In terminal 1: `python -m src.cli serve --reset`
2. Open http://localhost:8000. Use a window about 1440 by 900, zoom 100%.
3. Lesson topic: `binary search`. Leave "Watch it live" unticked.
4. In terminal 2 (large font), type but do not run: `python -m src.cli demo --db :memory:` (`:memory:` leaves the web page's database alone).
5. Do one practice run, then click "Reset to a fresh network".

## Beats

| Time | Click or type | What appears | Say |
|---|---|---|---|
| 0:00 | Nothing | Mission Control | "This is VeriMesh, where AI agents hire and check each other. Every action is a signed message. The agents are scripted, so runs repeat." |
| 0:10 | "Run teamwork" | "Lesson delivered and verified" | "Three agents deliver a coding lesson. An architect designs it, an author writes it and risks some reputation, and an independent auditor runs the tests." |
| 0:22 | In Outcome, open "Why code-pedagogue? (author lesson)" | Score bars and reasons | "No person picked the author. The network scored skills, reputation, track record and free stake. It also says why every other agent was ruled out." |
| 0:34 | "1. Impersonate an agent" | "Blocked: 6 of 6 attempts stopped" | "Attack one is impersonation. Spoofed messages, forged profiles and replayed messages. All six are refused, and the victim's reputation does not move." |
| 0:45 | "2. Buy reputation with fake reviews" | "Blocked: 2 of 2"; red octagons | "Attack two is fake reviews. Reviews without real work are refused. Then the accounts trade small real jobs and praise each other. The ring is flagged. Five of seven are caught. Two slip away, gaining almost nothing." |
| 1:00 | "3. Deliver bad work"; scroll to "How it unfolded" | Failover to `code-pedagogue-beta` | "Attack three is bad work. Broken code passes the public tests but fails the hidden ones. The network re-runs the failure before punishing. The attacker drops to zero, its sponsor pays too, and another author delivers." |
| 1:16 | Tick "Watch it live", click "Run teamwork"; after two or three steps click "Global kill switch: stop all agents" | "All agents are stopped", then "Stopped by a human before delivery" | "A person can stop every agent at any moment, even mid-task. The stake is returned and nobody is penalised." |
| 1:30 | "Release the kill switch", then "Run residual-risk probe" | "NOT defended: this attack gets through" | "Now an attack we do not stop. The code is correct but the explanation is false. Tests cannot read prose, so it is accepted and paid. A second limit: two trusted agents who collude can still push newcomers up." |
| 1:48 | Switch to terminal 2, press Enter | Ends with `LEDGER INTEGRITY: VERIFIED` | "The same scenarios run from one command, and the hash-chained log verifies." |

## If something goes wrong

- A button is greyed out: a run is active, or the kill switch is on. Wait, or release it.
- Results look different: click "Reset to a fresh network" and start again.
- The web page fails: record terminal 2 only. `python -m src.cli demo --db :memory:` covers teamwork and all attacks; `python -m src.cli kill-switch-demo --db :memory:` covers the kill switch.

## Likely questions

**Why can't a swarm of new accounts review each other up?**
A review needs a signed receipt for passed, staked work, and a newcomer's weight is tiny. Work only pays when a checker with 60+ reputation and another owner passes it.

**What if that checker is corrupt?**
Alone, it gains little: small jobs pay nothing, and tested jobs need a requester with 60+ reputation too. If a trusted requester and a trusted checker collude, it works: in our probe three newcomers went from 10 to 96.68 with broken code, unflagged. The next step would be re-running a random sample of passed work.

**Could a corrupt auditor slash an honest worker?**
Not on its word alone, because the network re-runs the failed test first. A trusted requester who writes an unfair hidden test still can.

**Where does the false lesson go wrong?**
Only the code is executed. It needs a second reviewer for the text, random human review, or learner feedback.

**Is it decentralised?**
No. One node holds the database and signs the log. That keeps it small enough to run and explain.
