"""FastAPI HTTP and WebSocket service. Run one worker with the built-in simulator."""
import asyncio
import json
import logging
import os
import sqlite3
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from dotenv import load_dotenv
from fastapi import FastAPI, Depends, HTTPException, Header, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ConfigDict, field_validator

from .ai import AI, commentary_options, local_abuse, fact_catalog
from .cricket import TEAMS, MAX_OVERS, choose_outcome, delivery, new_innings, scorecard
from .security import hash_password, verify_password, normalize_email, token_digest, issue_session, public_user
from .storage import Store

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
log = logging.getLogger("krikbuzz")


class Hub:
    """Register + take replay cutoff atomically with publication; no socket I/O in lock."""
    def __init__(self):
        self.clients = set()

    def subscribe(self):
        queue = asyncio.Queue(maxsize=512)
        self.clients.add(queue)
        return queue

    def remove(self, queue):
        self.clients.discard(queue)

    def publish(self, message):
        # Share one immutable encoded payload across all client queues.
        payload = json.dumps(message, separators=(",", ":"), ensure_ascii=False)
        for queue in tuple(self.clients):
            if queue.full():
                self.remove(queue)
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait(None)  # disconnect slow consumer; resume from last seq
            else:
                queue.put_nowait(payload)


class MatchService:
    def __init__(self, store, ai):
        self.store, self.ai = store, ai
        self.lock = asyncio.Lock()
        self.hub = Hub()
        self.jobs = asyncio.Queue(maxsize=256)

    def snapshot(self):
        seq, state = self.store.state()
        return {"id": "demo", "name": "India vs Australia", "status": "live", "format": "6-over exhibition",
                "venue": "Bengaluru • Demo arena", "teams": TEAMS, "seq": seq,
                "scoreboard": scorecard(state), "connectedFans": len(self.hub.clients),
                "aiMode": self.ai.status, "recentBalls": self.store.latest_balls(),
                "summary": self.summary()}

    def summary(self):
        row = self.store.db.execute("SELECT payload FROM summaries WHERE match_id='demo' ORDER BY innings DESC LIMIT 1").fetchone()
        return json.loads(row["payload"]) if row else None

    async def step(self, outcome=None):
        async with self.lock:
            with self.store.transaction():
                seq, state = self.store.state()
                if state["ended"]:
                    p = {"battingTeam": state["battingTeam"], "runs": state["runs"],
                         "wickets": state["wickets"], "overs": scorecard(state)["overs"]}
                    target = state["runs"] + 1 if state["innings"] % 2 else None
                    state = new_innings(state["innings"] + 1, target, p if target is not None else None)
                ball = delivery(state, outcome or choose_outcome())
                ball.update({"type": "ball", "matchId": "demo", "seq": seq + 1, "timestamp": time.time(),
                             "commentary": commentary_options(ball)["A"], "commentaryMode": "local"})
                self.store.db.execute("INSERT INTO balls VALUES('demo',?,?,?,?,NULL)",
                                      (ball["seq"], ball["innings"], ball["over"], json.dumps(ball)))
                self.store.db.execute("UPDATE match_state SET seq=?,state=? WHERE id='demo'", (ball["seq"], json.dumps(state)))
                if ball["overComplete"]:
                    self.store.settle(ball["innings"], ball["over"], ball["overTotal"])
                immediate_summary = None
                if state["ended"]:
                    self.store.void_pending(ball["innings"])
                    facts = fact_catalog(state, [])
                    immediate_summary = {"innings":state["innings"],"team":state["battingTeam"],
                                         "highlights":[facts["SCORE"],facts["TOP"],facts["BOUNDARIES"]]}
                    self.store.db.execute("INSERT OR REPLACE INTO summaries VALUES('demo',?,?)",
                                          (state["innings"],json.dumps(immediate_summary)))
            # Commit precedes publication, and publication shares the subscription lock.
            self.hub.publish(ball)
            if ball["overComplete"] or state["ended"]:
                self.hub.publish({"type": "leaderboard", "leaderboard": self.store.board()})
            if immediate_summary:
                self.hub.publish({"type":"summary",**immediate_summary})
            # Put jobs after the live event; never wait for a model call in this path.
            if not self.jobs.full():
                self.jobs.put_nowait(("commentary", ball))
            if state["ended"] and not self.jobs.full():
                self.jobs.put_nowait(("summary", state))
            return ball

    async def ai_worker(self):
        while True:
            kind, payload = await self.jobs.get()
            try:
                if kind == "commentary":
                    line, mode = await self.ai.commentary(payload)
                    async with self.lock:
                        updated = {**payload, "commentary": line, "commentaryMode": mode}
                        self.store.db.execute("UPDATE balls SET commentary=?,payload=? WHERE match_id='demo' AND seq=?",
                                              (line, json.dumps(updated), payload["seq"]))
                        if line != payload["commentary"] or mode != payload["commentaryMode"]:
                            self.hub.publish({"type": "commentary", "seq": payload["seq"], "commentary": line, "commentaryMode": mode})
                else:
                    highlights = await self.ai.highlights(payload)
                    summary = {"innings": payload["innings"], "team": payload["battingTeam"], "highlights": highlights}
                    async with self.lock:
                        self.store.db.execute("INSERT OR REPLACE INTO summaries VALUES('demo',?,?)",
                                              (payload["innings"], json.dumps(summary)))
                        self.hub.publish({"type": "summary", **summary})
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Background AI job failed; event remains stored")
            finally:
                self.jobs.task_done()

    async def simulator(self, interval):
        while True:
            await asyncio.sleep(interval)
            try:
                await self.step()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Simulator error; retrying on next scheduled tick")

    async def predict(self, uid, data):
        async with self.lock:
            with self.store.transaction():
                _, state = self.store.state()
                if self.store.db.execute("SELECT 1 FROM predictions WHERE match_id='demo' AND user_id=? AND innings=? AND over_no=?",
                                         (uid, data.innings, data.over)).fetchone():
                    raise HTTPException(409, "You already predicted this over.")
                if data.innings != scorecard(state)["predictionInnings"] or scorecard(state)["predictionOver"] != data.over:
                    raise HTTPException(409, "Prediction locked or not the next open over. Refresh the match.")
                self.store.db.execute("INSERT INTO predictions(match_id,user_id,innings,over_no,bucket) VALUES('demo',?,?,?,?)",
                                      (uid,data.innings,data.over,data.bucket))
            return {"innings": data.innings, "over": data.over, "bucket": data.bucket, "status": "pending", "points": 0}

    async def add_chat(self, user, text):
        # Limit all attempts, including blocked abusive requests, using per-user sliding window.
        now = time.time()
        async with self.lock:
            if not hasattr(self, "attempts"):
                self.attempts = {}
            # Purge inactive users opportunistically to keep memory bounded.
            self.attempts = {k: v for k,v in self.attempts.items() if v and v[-1] > now - 10}
            times = self.attempts.setdefault(user["id"], deque())
            while times and times[0] <= now - 10:
                times.popleft()
            if len(times) >= 5:
                raise HTTPException(429, "Too many messages. Try again in 10 seconds.", headers={"Retry-After":"10"})
            times.append(now)
        decision = await self.ai.moderate(text)
        if decision is False:
            raise HTTPException(422, "Message blocked by moderation. Keep the conversation respectful.")
        if decision is None:
            raise HTTPException(503, "Moderation is temporarily unavailable; please retry.")
        async with self.lock:
            with self.store.transaction():
                now = time.time()
                count = self.store.db.execute("SELECT COUNT(*) FROM chat WHERE user_id=? AND created>?", (user["id"], now-10)).fetchone()[0]
                if count >= 5:
                    raise HTTPException(429, "Too many messages. Try again in 10 seconds.", headers={"Retry-After":"10"})
                cur = self.store.db.execute("INSERT INTO chat(match_id,user_id,text,created) VALUES('demo',?,?,?)", (user["id"],text,now))
                message = {"id":cur.lastrowid,"userId":user["id"],"name":user["name"],"text":text,"timestamp":now}
            self.hub.publish({"type":"chat","message":message})
            return message


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")

class Signup(Strict):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=8, max_length=128)
    name: str = Field(min_length=1, max_length=60)

    @field_validator("name")
    @classmethod
    def trim_name(cls, value):
        value = value.strip()
        if not value: raise ValueError("Display name is required")
        return value

class Login(Strict):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=128)

class Prediction(Strict):
    innings: int = Field(ge=1)
    over: int = Field(ge=1, le=MAX_OVERS)
    bucket: Literal["0-5","6-10","11+"]

class Chat(Strict):
    text: str = Field(min_length=1, max_length=300)

    @field_validator("text")
    @classmethod
    def trim_text(cls, value):
        value = value.strip()
        if not value: raise ValueError("Message is required")
        return value

class Ask(Strict):
    question: str = Field(min_length=1,max_length=500)

    @field_validator("question")
    @classmethod
    def trim_question(cls, value):
        value = value.strip()
        if not value: raise ValueError("Question is required")
        return value

class Simulate(Strict):
    outcome: Literal["0","1","2","3","4","6","W","WD"] | None = None


def create_app(db_path=None, simulate=True):
    @asynccontextmanager
    async def lifespan(app):
        store = Store(db_path or os.getenv("DB_PATH", str(ROOT / "data" / "krikbuzz.db")))
        ai = AI()
        service = MatchService(store, ai)
        app.state.service = service
        app.state.auth_attempts = defaultdict(deque)
        app.state.ask_attempts = defaultdict(deque)
        email, password = os.getenv("ADMIN_EMAIL",""), os.getenv("ADMIN_PASSWORD","")
        if email or password:
            if not email or len(password) < 12:
                raise RuntimeError("Set ADMIN_EMAIL and ADMIN_PASSWORD (at least 12 characters).")
            email = normalize_email(email)
            row = store.db.execute("SELECT role FROM users WHERE email=?", (email,)).fetchone()
            if row and row["role"] != "admin":
                raise RuntimeError("Admin email already belongs to a fan; use a new address.")
            if not row:
                store.db.execute("INSERT INTO users(email,name,password_hash,role) VALUES(?,?,?,'admin')",
                                 (email,"Match Admin",await asyncio.to_thread(hash_password,password)))
        tasks = [asyncio.create_task(service.ai_worker()) for _ in range(3)]
        if simulate:
            interval = max(0.25, min(2.9, float(os.getenv("BALL_INTERVAL","2.5"))))
            tasks.append(asyncio.create_task(service.simulator(interval)))
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await ai.close()
            store.db.close()

    app = FastAPI(title="Krikbuzz Live", version="1.0.0", lifespan=lifespan)

    @app.middleware("http")
    async def security_headers(request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        if request.url.path in ("/docs", "/redoc"):
            # FastAPI's bundled documentation HTML uses CDN assets and inline bootstrap.
            # Keep these exceptions isolated to docs; the fan UI has strict same-origin CSP.
            response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self' https://cdn.jsdelivr.net 'unsafe-inline'; style-src 'self' https://cdn.jsdelivr.net 'unsafe-inline'; img-src 'self' data: https:; connect-src 'self'; font-src 'self' data: https:; object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
        else:
            response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self' ws: wss:; font-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def svc():
        return app.state.service

    def match(mid):
        if mid != "demo":
            raise HTTPException(404,"Match not found.")

    async def user(authorization: str | None = Header(default=None)):
        if not authorization or not authorization.startswith("Bearer ") or len(authorization) > 200:
            raise HTTPException(401,"Authentication required.",headers={"WWW-Authenticate":"Bearer"})
        row = svc().store.db.execute("SELECT u.* FROM sessions s JOIN users u ON s.user_id=u.id WHERE s.digest=? AND s.expires>?",
                                    (token_digest(authorization[7:]),time.time())).fetchone()
        if not row:
            raise HTTPException(401,"Invalid or expired session.",headers={"WWW-Authenticate":"Bearer"})
        return public_user(row)

    def request_limit(request, attempts, limit):
        key = request.client.host if request.client else "unknown"
        now = time.monotonic()
        for ip in list(attempts):
            if attempts[ip] and attempts[ip][-1] <= now-60:
                del attempts[ip]
        window = attempts[key]
        while window and window[0] <= now-60:
            window.popleft()
        if len(window) >= limit:
            raise HTTPException(429,"Too many requests. Try again in a minute.")
        window.append(now)

    @app.get("/api/health")
    async def health():
        return {"status":"ok"}

    @app.post("/api/auth/signup", status_code=201)
    async def signup(data: Signup, request: Request):
        request_limit(request,app.state.auth_attempts,120)
        try:
            email=normalize_email(data.email)
        except ValueError as e:
            raise HTTPException(422,str(e))
        if local_abuse(data.name):
            raise HTTPException(422,"Please choose a respectful display name.")
        if svc().store.db.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
            raise HTTPException(409,"An account with that email already exists.")
        hashed=await asyncio.to_thread(hash_password,data.password)
        async with svc().lock:
            try:
                with svc().store.transaction():
                    cur=svc().store.db.execute("INSERT INTO users(email,name,password_hash,role) VALUES(?,?,?,'fan')",
                                               (email,data.name,hashed))
                    uid=cur.lastrowid
                    token=issue_session(svc().store.db,uid)
            except sqlite3.IntegrityError:
                raise HTTPException(409,"An account with that email already exists.")
        return {"token":token,"user":{"id":uid,"email":email,"name":data.name,"role":"fan"}}

    @app.post("/api/auth/login")
    async def login(data: Login, request: Request):
        request_limit(request,app.state.auth_attempts,120)
        try:
            email=normalize_email(data.email)
        except ValueError:
            raise HTTPException(401,"Invalid email or password.")
        row=svc().store.db.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        fake="pbkdf2_sha256$600000$00000000000000000000000000000000$" + "0"*64
        verified=await asyncio.to_thread(verify_password,data.password,row["password_hash"] if row else fake)
        if not row or not verified:
            raise HTTPException(401,"Invalid email or password.")
        async with svc().lock:
            token=issue_session(svc().store.db,row["id"])
        return {"token":token,"user":public_user(row)}

    @app.get("/api/auth/me")
    async def me(current=Depends(user)):
        return {"user":current}

    @app.post("/api/auth/logout")
    async def logout(authorization: str = Header(), current=Depends(user)):
        async with svc().lock:
            svc().store.db.execute("DELETE FROM sessions WHERE digest=?", (token_digest(authorization[7:]),))
        return {"status":"ok"}

    @app.get("/api/matches")
    async def matches():
        return {"matches":[svc().snapshot()]}

    @app.get("/api/matches/{mid}")
    async def match_detail(mid: str):
        match(mid)
        return svc().snapshot()

    @app.get("/api/matches/{mid}/balls")
    async def balls(mid: str,since: int=Query(0,ge=0)):
        match(mid)
        return {"balls":svc().store.balls(since)}

    @app.post("/api/matches/{mid}/predictions",status_code=201)
    async def prediction(mid: str,data: Prediction,current=Depends(user)):
        match(mid)
        return {"prediction":await svc().predict(current["id"],data)}

    @app.get("/api/matches/{mid}/predictions")
    async def predictions(mid: str,current=Depends(user)):
        match(mid)
        return {"predictions":svc().store.predictions(current["id"])}

    @app.get("/api/matches/{mid}/leaderboard")
    async def leaderboard(mid: str):
        match(mid)
        return {"leaderboard":svc().store.board()}

    @app.get("/api/matches/{mid}/chat")
    async def chat_history(mid: str):
        match(mid)
        return {"messages":svc().store.chat()}

    @app.post("/api/matches/{mid}/chat",status_code=201)
    async def post_chat(mid: str,data: Chat,current=Depends(user)):
        match(mid)
        return {"message":await svc().add_chat(current,data.text)}

    @app.post("/api/matches/{mid}/ask")
    async def ask(mid: str,data: Ask,request: Request):
        match(mid)
        request_limit(request,app.state.ask_attempts,30)
        # Read a consistent snapshot before calling the model. Only current innings balls
        # are needed for grounded statistics; never include chat or account data.
        async with svc().lock:
            seq,state=svc().store.state()
            first_innings = state["innings"] if state["inningsNumber"]==1 else state["innings"]-1
            rows=svc().store.db.execute("SELECT payload FROM balls WHERE match_id='demo' AND innings BETWEEN ? AND ? ORDER BY seq",(first_innings,state["innings"]))
            relevant=[json.loads(r["payload"]) for r in rows]
        answer,mode=await svc().ai.answer(data.question,state,relevant)
        return {"answer":answer,"asOfSeq":seq,"mode":mode}

    @app.post("/api/matches/{mid}/simulate")
    async def simulate_ball(mid: str,data: Simulate | None=None,current=Depends(user)):
        match(mid)
        if current["role"]!="admin":
            raise HTTPException(403,"Administrator access required.")
        return {"ball":await svc().step(data.outcome if data else None)}

    @app.websocket("/ws")
    async def ws(websocket: WebSocket,matchId: str="demo",since: int=Query(0,ge=0)):
        if matchId!="demo":
            await websocket.close(code=1008)
            return
        origin=websocket.headers.get("origin")
        allowed=[x.strip() for x in os.getenv("ALLOWED_ORIGINS","").split(",") if x.strip()]
        if origin and origin not in allowed and urlparse(origin).netloc != websocket.headers.get("host"):
            await websocket.close(code=1008)
            return
        service=svc()
        async with service.lock:
            cutoff,_=service.store.state()
            queue=service.hub.subscribe() if since<=cutoff else None
        if queue is None:
            await websocket.accept()
            await websocket.close(code=1008,reason="Sequence ahead of server")
            return
        try:
            await websocket.accept()
        except BaseException:
            service.hub.remove(queue)
            raise
        async def send():
            # Replay in pages without holding the lock during socket operations.
            cursor=since
            while cursor<cutoff:
                chunk_end=min(cutoff,cursor+250)
                for ball in service.store.balls(cursor,chunk_end):
                    await asyncio.wait_for(websocket.send_json(ball),timeout=5)
                cursor=chunk_end
            while True:
                payload=await queue.get()
                if payload is None:
                    await websocket.close(code=1013,reason="Slow consumer; reconnect with last seq")
                    return
                await asyncio.wait_for(websocket.send_text(payload),timeout=5)
        async def receive():
            while True:
                await websocket.receive_text()
        sender=asyncio.create_task(send())
        receiver=asyncio.create_task(receive())
        try:
            done,_=await asyncio.wait((sender,receiver),return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except (WebSocketDisconnect,asyncio.TimeoutError,asyncio.CancelledError,RuntimeError,OSError):
            pass
        finally:
            service.hub.remove(queue)
            sender.cancel(); receiver.cancel()
            try:
                await asyncio.gather(sender,receiver,return_exceptions=True)
            except asyncio.CancelledError:
                pass

    web=ROOT/"web"
    @app.get("/",include_in_schema=False)
    async def index():
        return FileResponse(web/"index.html",headers={"Cache-Control":"no-cache"})

    app.mount("/assets",StaticFiles(directory=web),name="assets")
    @app.get("/sw.js",include_in_schema=False)
    async def sw():
        return FileResponse(web/"sw.js",media_type="application/javascript",headers={"Cache-Control":"no-cache","Service-Worker-Allowed":"/"})
    @app.get("/manifest.webmanifest",include_in_schema=False)
    async def manifest():
        return FileResponse(web/"manifest.webmanifest",media_type="application/manifest+json")
    return app

app=create_app()
