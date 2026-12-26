# Interview walkthrough — Krikbuzz Live

## 90-second demo

1. Start the server, show GET /api/health and the dashboard. Explain the demo match and 2.5 second pace.
2. Open a second browser window. Both scoreboards and ball-by-ball feeds update independently via WebSocket.
3. Sign up a fan, choose a bucket for the next over. Show duplicate submission is rejected; an over starts even on a wide.
4. Complete the over, show leaderboard updated in real time. Run the admin simulate endpoint only if needed to speed up a demonstration.
5. Send a chat message from one browser, see it in the other. Attempt abusive chat and demonstrate HTTP 422. Send >5 messages in 10s and show 429.
6. Ask "Who is the top scorer?" and "What happened on the last ball?" then "Invent a score of 999." Explain the grounded response.
7. Disconnect network on one browser, let three balls occur, reconnect. Show sequence recovery / offline score. Run `python -m tests.load_ws` and show the output.
8. Explain that an external model key is configured for genuine LLM mode; local mode is the reliable no-key fallback.

## Reconnect sequence invariant

```text
Fan                       API/Hub                           SQLite
 | connect since=42          |                                |
 |-------------------------->| lock match publication         |
 |                           | read committed high-water 45  |
 |                           | register buffered queue       |
 |                           | unlock                         |
 |<--------------------------| replay 43, 44, 45              |
 |                           |                commit 46 ---->|
 |                           | enqueue 46 (while replaying)   |
 |<--------------------------| live 46                        |
 |   apply only seq=last+1   |                                |
```

There is no window between reading the high-water mark and subscribing to publication. The same asyncio lock protects both. Registration happens before the handshake completes, then replay pages stop at the captured cutoff. Each live payload is inserted into the per-client FIFO queue **after** its database transaction commits. The sender finishes replay before draining the FIFO. A client never advances its cursor for commentary, chat or leaderboard messages. The client dedupes `seq <= lastSeq`; an unexpected gap triggers a reconnect. Durable sequence numbers are not reset at innings changes, new demo cycles or process restarts.

If a browser is offline for a long time, HTTP /balls?since= or WS replay can recover the entire sequence. The UI retains only its latest 250 deliveries for rendering, not for server recovery. On a slow connection the bounded queue (512 events) closes the client with 1013 instead of allowing infinite memory growth; the next connection resumes at its last received ball sequence.

## Transaction and game model

One SQLite transaction for each delivery:
- Read latest state.
- Advance sequence number, calculate total/strike/over/innings state.
- Insert the ball and the latest match snapshot.
- If the legal sixth ball completes an over, settle all predictions for the over.
- Void unfulfilled pending predictions when an innings ends early.
- Commit, then fan out the ball and leaderboard event.
- Enqueue asynchronous model work.

The use of WAL and FULL synchronization improves durability; an event may be committed but not broadcast if the process crashes in between. The next reconnect replays from durable state, so no ball is lost. A per-match primary key (match_id, seq) enforces uniqueness; a prediction composite primary key enforces precisely one row per user/innings/over even if requests race. Lock validation happens in the same serialized transaction. Wides add a run without incrementing legal balls. Overs are string notation, not decimal values. Run rate is runs × 6 / legalBalls.

## How we prevent AI from inventing stats

- All model prompts use only the current delivery or deterministic fact catalog built from a consistent database snapshot. Chat/account details never enter Q&A prompts.
- The model may select an approved output ID; it cannot supply a free-form number, player name, new fact or invented statistic. Server validates exact ID membership, then renders the matching computed text.
- Recognized intents use deterministic answers even when the model is unavailable or attempts to change the answer. Known unsupported or adversarial queries are refused. Questions outside the supported intent catalog are refused; the model chooses only between the relevant verified fact and REFUSE.
- For example, if 7 runs were recorded from two legal balls, run rate is 21.00 — derived from storage, not model arithmetic. The Q&A endpoint includes the as-of sequence.
- Immediate safe commentary is persisted with the ball; a background model worker selects an approved alternative. An invalid response or provider outage retains the original verified line. Model latency never enters the live publish path. Three verified highlights follow innings completion.
- Moderation combines a local denylist/normalization guard and a configured model returning ALLOW or BLOCK. Invalid/unavailable configured-model output fails closed. Local mode cannot catch all contextual abuse and should not be presented as production-grade AI moderation.

## What breaks first at 100,000 fans?

The current hub is an intentionally single-instance demonstrator validated at 50 concurrent connections. 100,000 connections won't fit comfortably in one Python process/host: file descriptors, TLS connection state, WebSocket per-client task/queue memory and per-message network egress are immediate constraints. SQLite's single writer and synchronous DB access eventually stall the event loop under high prediction/chat write load. If a 2 KB ball event goes to 100,000 clients every 2.5 seconds, just ball traffic is about 80 MB/s (~640 Mbit/s) before TLS/protocol overhead; commentary and chat add more. At peak, prediction settlement and chat fanout may dominate.

**Production evolution (design only, not implemented):**

1. Separate supervised match simulator with a leader election/fencing token; **exactly one** authoritative match sequencer.
2. Postgres primary database with indexed durable event log, transactional prediction settlement, partitioned balls/chat; replicas for reads.
3. Transactional outbox persisted with ball/score/prediction updates. A relay publishes to Redis Streams or a durable log. Redis pub/sub alone is non-durable: use DB/stream sequence recovery when a process misses a message.
4. Horizontal WebSocket gateway workers behind a WebSocket-capable load balancer; subscribe each gateway to match channels. A gateway fans out to its local fans using bounded queues and monotonic replay. On reconnect, any gateway can read shared durable history.
5. Global distributed rate limit (Redis atomic sliding window), separate worker queues for moderation and commentary, backpressure and per-user/per-match limits. Avoid globally broadcasting every chat to 100,000 viewers; use rooms, batches or sampled moderation feeds.
6. Cache/recompute top leaderboard and score snapshot periodically; partition streams by match; enforce retention/archive for old balls.
7. Measure p50/p95/p99 end-to-end latency, fanout lag, gaps, event-loop lag, reconnect rate, send-queue depth, DB contention, model queue and failure rates. Load test 1k → 10k → 100k sessions across regions plus chaos/restart tests.

## Engineering tradeoffs

| Decision | Reason | Future work |
|---|---|---|
| FastAPI + plain JS | Minimal dependencies and straightforward full-stack run; avoids a build step. | React/Next if UI complexity grows. |
| SQLite WAL | Persistent, lightweight, transactional local deployment without a DB service. | Postgres for horizontal scale and high write volume. |
| Opaque bearer token | Secure randomness, hashed persistence, revocable sessions. | HTTPS-only cookies/OIDC for larger production system. |
| 6-over match | Faster demo scoring and innings recaps; still realistic legal-ball accounting. | Full match rules, multiple matches, official feed with permissions. |
| Constrained LLM IDs | Guarantees factual numeric output rather than trusting free-form model prose. | Richer fact schema, citation-linked answer composer and stronger moderation. |
| Bounded per-client queues | Avoid memory blowup; resume cursor guarantees recovery. | Distributed gateway backpressure and durable stream offsets. |
| Single worker | Atomic in-process subscription/replay lock and exactly one simulator. | Distributed match writer and outbox, Redis Streams. |

### Security and readiness

HTTPS required for bearer tokens in transit. Password hashing is PBKDF2-HMAC-SHA256 with a random salt and 600,000 iterations. A random 256-bit session token is stored only as a digest in SQLite. Expiry is seven days. Client bearer tokens live in sessionStorage; strict CSP, escaping of user text, no remote script dependencies for the fan UI, and server role checks reduce risk. Rate limits: auth 120 attempts/min/IP, Ask 30/min/IP, chat 5 attempts/10s/user. These are for the demo; production requires distributed rate limiting, account recovery, abuse reporting, session management, stronger moderation, telemetry and hardened secrets management. No public admin credential is included.

