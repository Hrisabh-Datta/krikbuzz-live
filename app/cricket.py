"""Pure cricket domain rules; innings IDs never repeat across demo cycles."""
import random

TEAMS = [
    {"code": "IND", "name": "India", "players": ["Aarav Sharma", "Rohan Mehta", "Kabir Rao", "Dev Patel", "Ishaan Verma", "Nikhil Das", "Arjun Sen", "Vikram Singh", "Samar Khan", "Neil Iyer", "Ravi Joshi"]},
    {"code": "AUS", "name": "Australia", "players": ["Oliver Reed", "Jack Miller", "Noah Clarke", "Liam Hughes", "Henry Scott", "Lucas Martin", "Ethan Price", "Max Taylor", "Oscar Lane", "James Ford", "Leo Brooks"]},
]
MAX_OVERS = 6
BUCKETS = ("0-5", "6-10", "11+")


def bucket_for(runs):
    return BUCKETS[0 if runs <= 5 else 1 if runs <= 10 else 2]


def prediction_points(guess, actual):
    distance = abs(BUCKETS.index(guess) - BUCKETS.index(actual))
    return (10, 3, 0)[distance]


def new_innings(innings=1, target=None, previous=None):
    team = TEAMS[(innings - 1) % 2]
    return {
        "innings": innings, "cycle": (innings - 1) // 2 + 1,
        "inningsNumber": (innings - 1) % 2 + 1,
        "battingTeam": team["code"], "bowlingTeam": TEAMS[innings % 2]["code"],
        "runs": 0, "wickets": 0, "legalBalls": 0, "overRuns": 0, "overDeliveries": 0,
        "striker": team["players"][0], "nonStriker": team["players"][1],
        "nextBatter": 2, "batters": {p: {"runs": 0, "balls": 0, "fours": 0, "sixes": 0, "out": False} for p in team["players"][:2]},
        "target": target, "previous": previous, "ended": False
    }


def scorecard(s):
    legal = s["legalBalls"]
    over = legal // 6 + 1
    prediction_over = over + (1 if s["overDeliveries"] else 0)
    prediction_innings = s["innings"]
    if s["ended"]:
        prediction_over = 1
        prediction_innings += 1
    elif prediction_over > MAX_OVERS:
        prediction_over = None
    return {**s, "overs": f"{legal // 6}.{legal % 6}",
            "runRate": round(s["runs"] * 6 / legal, 2) if legal else 0.0,
            "currentOver": min(over, MAX_OVERS), "predictionOver": prediction_over, "predictionInnings": prediction_innings,
            "maxOvers": MAX_OVERS}


def choose_outcome():
    return random.choices(["0", "1", "2", "3", "4", "6", "W", "WD"],
                          [23, 34, 12, 2, 15, 6, 5, 3])[0]


def delivery(s, event):
    """Mutates working state, returns precise event + completed-over marker."""
    if s["ended"]:
        raise ValueError("Completed innings")
    if event not in ("0", "1", "2", "3", "4", "6", "W", "WD"):
        raise ValueError("Unsupported outcome")
    over = s["legalBalls"] // 6 + 1
    ball = s["legalBalls"] % 6 + 1
    striker = s["striker"]
    team = TEAMS[(s["innings"] - 1) % 2]
    bowling = TEAMS[s["innings"] % 2]
    bowler = bowling["players"][10 - (over - 1) % 4]
    legal = event != "WD"
    wicket = event == "W"
    bat_runs = int(event) if event.isdigit() else 0
    extras = 1 if event == "WD" else 0
    total = bat_runs + extras
    s["runs"] += total
    s["overRuns"] += total
    s["overDeliveries"] += 1
    batter = s["batters"][striker]
    if legal:
        s["legalBalls"] += 1
        batter["balls"] += 1
    batter["runs"] += bat_runs
    batter["fours"] += bat_runs == 4
    batter["sixes"] += bat_runs == 6
    if wicket:
        s["wickets"] += 1
        batter["out"] = True
        if s["nextBatter"] < 11:
            new = team["players"][s["nextBatter"]]
            s["nextBatter"] += 1
            s["batters"][new] = {"runs": 0, "balls": 0, "fours": 0, "sixes": 0, "out": False}
            s["striker"] = new
    elif bat_runs % 2:
        s["striker"], s["nonStriker"] = s["nonStriker"], s["striker"]
    complete = legal and s["legalBalls"] % 6 == 0
    over_total = s["overRuns"]
    if complete:
        s["overRuns"] = s["overDeliveries"] = 0
        s["striker"], s["nonStriker"] = s["nonStriker"], s["striker"]
    s["ended"] = (s["legalBalls"] >= MAX_OVERS * 6 or s["wickets"] >= 10
                  or (s["target"] is not None and s["runs"] >= s["target"]))
    return {
        "innings": s["innings"], "over": over, "ball": ball, "legal": legal,
        "runs": total, "batterRuns": bat_runs, "extras": extras, "wicket": wicket,
        "outcome": event, "batter": striker, "bowler": bowler,
        "overComplete": complete, "overTotal": over_total,
        "scoreboard": scorecard(s)
    }
