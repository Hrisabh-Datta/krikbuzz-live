"""Real loopback TCP benchmark: 50 WebSocket clients, timed fan-out and replay.

Usage: python -m tests.load_ws [--base-url http://your-server:8000]
Without --base-url starts a temporary isolated Uvicorn server with a live simulator.
Remote mode uses the deployed simulator (no administrator credentials needed).
"""
import argparse
import asyncio
import json
import os
import socket
import statistics
import tempfile
import time
from urllib.parse import urlparse
from unittest.mock import patch

import httpx
import uvicorn
import websockets
from app.main import create_app


async def next_ball(ws, timeout=8):
    async def receive():
        while True:
            event=json.loads(await ws.recv())
            if event.get("type")=="ball":
                return event,time.time()
    return await asyncio.wait_for(receive(),timeout)


async def benchmark(base_url, clients=50, rounds=5, limit=1.0):
    async with httpx.AsyncClient(base_url=base_url,trust_env=False,timeout=10) as http:
        m=(await http.get("/api/matches/demo")).json()
        start=m["seq"]
        # When measuring a remote machine, estimate clock offset via API Date is
        # not accurate enough. Measure each delivery's arrival spread too.
        parsed=urlparse(base_url)
        ws_url=("wss" if parsed.scheme=="https" else "ws")+"://"+parsed.netloc+"/ws?matchId=demo&since="
        peers=await asyncio.gather(*[websockets.connect(ws_url+str(start),proxy=None,open_timeout=15) for _ in range(clients)])
        latencies=[];spreads=[];sequences=[]
        # Select only messages generated after ALL sockets are connected for
        # the live fanout benchmark; separately check sequence continuity of backlog.
        ready_seq=(await http.get("/api/matches/demo")).json()["seq"]
        try:
            expected=start+1
            while len(sequences)<rounds:
                events=await asyncio.gather(*[next_ball(peer) for peer in peers])
                assert all(b["seq"]==expected for b,_ in events),f"Gap or reorder at seq {expected}"
                times=[t for _,t in events]
                if expected>ready_seq:
                    sequences.append(expected)
                    spreads.append((max(times)-min(times))*1000)
                    latencies.extend((t-b["timestamp"])*1000 for b,t in events)
                    print(f"seq={expected} delivered to {clients}/{clients}; spread={spreads[-1]:.2f} ms",flush=True)
                expected+=1
            last=expected-1
            # Disconnect a fan, wait for three more live deliveries, then use old cursor.
            await peers[-1].close()
            peers=peers[:-1]
            for want in range(last+1,last+4):
                events=await asyncio.gather(*[next_ball(p) for p in peers])
                assert all(b["seq"]==want for b,_ in events)
            reconnect=await websockets.connect(ws_url+str(last),proxy=None)
            peers.append(reconnect)
            missed=[]
            for want in range(last+1,last+4):
                ball,_=await next_ball(reconnect)
                assert ball["seq"]==want
                missed.append(ball["seq"])
            # First live event following replay must also be contiguous.
            all_events=await asyncio.gather(*[next_ball(p) for p in peers])
            assert all(b["seq"]==last+4 for b,_ in all_events)
            http_replay=(await http.get("/api/matches/demo/balls",params={"since":last})).json()["balls"]
            assert [b["seq"] for b in http_replay][:4]==list(range(last+1,last+5))
            print("Replay verified:",missed,"then live",last+4,flush=True)
            print(f"Fan-out spread p95: {statistics.quantiles(spreads,n=20,method='inclusive')[18]:.2f} ms; max: {max(spreads):.2f} ms",flush=True)
            assert max(spreads)<limit*1000
            if parsed.hostname in ("localhost","127.0.0.1"):
                print(f"Local event-to-receive p95: {statistics.quantiles(latencies,n=20,method='inclusive')[18]:.2f} ms; max: {max(latencies):.2f} ms",flush=True)
                assert max(latencies)<limit*1000
            else:
                print("Remote server/client clocks may differ; only arrival spread is asserted.",flush=True)
            print(f"PASS: {clients} clients × {rounds} live balls, zero sequence gaps; ordered reconnect and HTTP replay.",flush=True)
        finally:
            await asyncio.gather(*[p.close() for p in peers],return_exceptions=True)


async def local(clients,rounds,interval):
    with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,{"BALL_INTERVAL":str(interval),"ADMIN_EMAIL":"","ADMIN_PASSWORD":"","LLM_API_KEY":""}):
        # Real TCP on an OS-assigned loopback port; all clients run in one test process.
        sock=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
        cfg=uvicorn.Config(create_app(directory+"/bench.db"),log_level="warning",lifespan="on")
        server=uvicorn.Server(cfg)
        task=asyncio.create_task(server.serve(sockets=[sock]))
        try:
            for _ in range(100):
                if server.started:break
                if task.done():await task
                await asyncio.sleep(.02)
            assert server.started,"Uvicorn did not start"
            await benchmark(f"http://127.0.0.1:{port}",clients,rounds)
        finally:
            server.should_exit=True
            await task
            sock.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--base-url")
    parser.add_argument("--clients",type=int,default=50)
    parser.add_argument("--rounds",type=int,default=5)
    parser.add_argument("--interval",type=float,default=2.5,help="Local simulator interval")
    args=parser.parse_args()
    asyncio.run(benchmark(args.base_url,args.clients,args.rounds) if args.base_url else local(args.clients,args.rounds,args.interval))
