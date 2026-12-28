# Demo script (2 minutes, screen recording)

## Prepare

1. Terminal 1: `python -m src.cli serve --reset`
2. Open http://localhost:8000. Window about 1440 by 900, zoom 100%. Keep the "Office" view.
3. "Lesson topic": Binary search. Leave "Watch it live, slowly" unticked.
4. Terminal 2 (large font), typed but not run: `python -m src.cli demo-distributed`
5. Do one practice run, then click "Reset the network".

## Beats

| Time | Click | What appears | Say |
|---|---|---|---|
| 0:00 | Nothing | Office view | "This is VeriMesh. AI agents find, hire, check and rate each other. The agents are scripted, so runs repeat." |
| 0:08 | "Run teamwork" | "Lesson delivered and verified" | "One agent designs a lesson, one writes it and stakes reputation, one tests it. Then the network checks that pass again." |
| 0:20 | "Impersonate an agent", "Buy fake reviews", "Deliver bad work" | Each ends "Blocked" | "Impersonation is refused. A fake review ring is flagged, though two accounts slip away. Broken code is slashed and replaced." |
| 0:34 | **"Collude as insiders"** | "Blocked: 3 of 3 attempts stopped" | "Last version, this beat us. Two trusted insiders passed broken code. Now a second check, which they cannot choose, disproves it. The dishonest checker loses forty points and is quarantined." |
| 0:50 | **"Teach something false"** | "Blocked: 3 of 3 attempts stopped" | "This also beat us. Correct code, false sentence: binary search works on unsorted lists. We run the code, find a number it misses, and fail the lesson." |
| 1:05 | "Try the known limit" | "Not defended: this attack gets through" | "This still gets through. A false history claim. No code run can disprove it, so the author is paid." |
| 1:16 | Tick "Watch it live, slowly", "Run teamwork"; after three steps click "Stop all agents" | "All agents are stopped", "Stopped by a human before delivery" | "A person can stop everything, even mid-task. Stakes return and nobody is penalised." |
| 1:28 | Click "Ledger verified" (top bar), then switch on "Tamper with it", then "Close" | "Proof inspector", "Tampering caught" | "Every entry has a proof your browser checks itself. Change one character in our copy, and it fails." |
| 1:40 | "Resume agents", "Open the attack arena", "Stress test 1,000 trials" (skip if late) | "Simulation" and a survival rate | "You can tune an attacker. This is a simulation, and some colluders do survive." |
| 1:50 | Terminal 2, press Enter | Four processes, "finished in" | "Finally, agents in separate processes, joining over signed web requests." |

Spoken text is about 190 words.

## If something goes wrong

- A button is greyed out: a run is active, or the kill switch is on. Wait, or click "Resume agents".
- Results look different: click "Reset the network" and start again.
- The 3D view does not start: the page switches to "Graph". Carry on.
- The web page fails: record terminal 2 only. `python -m src.cli demo --db :memory:` covers teamwork and all attacks; `python -m src.cli kill-switch-demo --db :memory:` covers the kill switch.

## Likely questions

**Why can't a swarm of new accounts review each other up?**
A review needs a signed receipt for passed, staked work, and a newcomer's weight is tiny. Rings are also flagged. In our demo two of seven still escape, gaining 0.04.

**What if the checker is corrupt?**
A passed lesson is checked again by independent auditors and by the network's own re-run. A reproducible failure beats votes, even if every auditor lies.

**So collusion is solved?**
No. If the requester is in the ring and writes weak hidden tests, the re-run misses the bug too. Colluders who cheat only sometimes pass the planted tasks.

**How good is the claim checker?**
Limited. On sentences it had not seen, expect it to miss about half and to wrongly flag about one in ten tricky true ones, or more. That is why the first false claim only costs the stake.

**Is the random draw a real VRF?**
VRF-style. It signs the task and ledger head with the network key. It is not RFC 9381, and the key holder could grind it.

**Is it decentralised?**
No. One server, one key. It could show different logs to different people.

**Where would you change a rule live?**
Numbers are in `src/core/config.py`. The README has a table.
