# Verification results

## Executed

- Python 3.12.16; FastAPI 0.141.1; Uvicorn 0.52.1; HTTPX 0.28.1; websockets 16.0.
- `python -m unittest discover -v`: **17 tests passed**. Domain rules, legal ball overs, wickets, prediction buckets, auth/roles, duplicate/locked predictions and settlement, innings rollover and voiding, chat broadcast/rate limit/moderation, grounded Q&A, AI mock guardrails, persistence/restart, nonblocking model, replay and static asset contract.
- `node --check web/app.js` and `node --check web/sw.js`: passed.
- Static HTML/JS check: all 52 referenced DOM IDs exist, no duplicate IDs.
- Real TCP localhost test, 50 WebSocket clients, normal simulator interval 2.5 seconds. No client gaps; five consecutive ball events delivered to all 50 clients, then three missed balls replayed before the next live ball. The accelerated 0.4 second test also passed.

Recorded normal-interval load output:

```text
seq=1 delivered to 50/50; spread=1.18 ms
seq=2 delivered to 50/50; spread=1.34 ms
seq=3 delivered to 50/50; spread=0.97 ms
seq=4 delivered to 50/50; spread=1.79 ms
seq=5 delivered to 50/50; spread=2.62 ms
Replay verified: [6, 7, 8] then live 9
Fan-out spread p95: 2.45 ms; max: 2.62 ms
Local event-to-receive p95: 12.46 ms; max: 13.06 ms
PASS: 50 clients × 5 live balls, zero sequence gaps; ordered reconnect and HTTP replay.
```

Timing is measured on one local machine, from the event timestamp set before durable storage to client reception, including commit and local socket delivery. It does not represent internet latency or a throughput guarantee. The remote benchmark validates sequence order and arrival spread (remote clock offset prevents comparing absolute server/client timestamps reliably). Results vary by hardware and deployment.

## Not executed / remaining acceptance checks

- Real external LLM calls: no provider credentials were supplied. Mocked adapter tests passed; run `python -m tests.llm_smoke` with your chosen API key and model.
- Full visual browser automation: the selected execution environment's Chromium executable was missing. The optional `tests/browser_smoke.py` is provided to run on a machine with Playwright Chromium. Visually verify both phone and desktop, and verify voice and notifications on supported secure browsers.
- Docker image build and public VPS deployment: no deployed public endpoint was supplied or provisioned. Docker configuration is included; run the deployment, health check and remote test before handing the live link to the evaluator.
- Redis multi-instance scale-out (G1) and closed-app Web Push are not implemented. The architecture walkthrough explains a production-scale approach.

