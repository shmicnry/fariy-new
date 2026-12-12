"""潮汐四连. Every command adds at most one legal, replayable move."""

from __future__ import annotations

from dataclasses import dataclass
from random import Random
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field

from .home import _change, _rows, check_enabled
from .service import fail
from .store import now, view

WIDTH, HEIGHT = 7, 6
ORDER = (4, 3, 5, 2, 6, 1, 7)
PLAYERS = {"duel": ("human", "fairy"), "watch": ("fairy", "rival")}
NAMES = {"human": "你", "fairy": "Fairy", "rival": "晚霞"}


def _cell(x, y):
    # One unused bit atop each column prevents a vertical run wrapping into the next.
    return 1 << ((x - 1) * (HEIGHT + 1) + y - 1)


def _lines():
    for dx, dy in ((1, 0), (0, 1), (1, 1), (1, -1)):
        for x in range(1, WIDTH + 1):
            for y in range(1, HEIGHT + 1):
                if x + 3 * dx <= WIDTH and 1 <= y + 3 * dy <= HEIGHT:
                    points = [(x + i * dx, y + i * dy) for i in range(4)]
                    yield sum(_cell(*p) for p in points), points


LINES = dict(_lines())
BASE = {x: _cell(x, 1) for x in ORDER}
MASK = {x: BASE[x] * ((1 << HEIGHT) - 1) for x in ORDER}


def _land(occupied, column):
    return (occupied + BASE[column]) & MASK[column]


def _four(stones):
    for stride in (1, HEIGHT, HEIGHT + 1, HEIGHT + 2):
        pairs = stones & (stones >> stride)
        if pairs & (pairs >> (2 * stride)):
            return True
    return False


def _choices(occupied):
    for col in ORDER:
        if bit := _land(occupied, col):
            yield col, bit


def _wins(mine, theirs):
    return sorted(col for col, bit in _choices(mine | theirs) if _four(mine | bit))


@dataclass(frozen=True)
class Position:
    first: int = 0
    second: int = 0

    @property
    def line(self):
        for mask, points in LINES.items():
            if self.first & mask == mask or self.second & mask == mask:
                return points
        return []

    @property
    def done(self):
        return bool(self.line) or (self.first | self.second).bit_count() == WIDTH * HEIGHT

    @property
    def side(self):
        return 1 + (self.first | self.second).bit_count() % 2

    @property
    def board(self):
        return [
            [
                1 if self.first & _cell(x, y) else 2 if self.second & _cell(x, y) else 0
                for x in range(1, WIDTH + 1)
            ]
            for y in range(HEIGHT, 0, -1)
        ]


def observe(columns):
    """Rebuild from the confirmed columns alone. Coordinates start at bottom left (1, 1)."""
    if len(columns) > WIDTH * HEIGHT:
        fail(409, "match_over")
    stones = [0, 0]
    for i, x in enumerate(columns):
        if type(x) is not int or x not in BASE:
            fail(422, "match_column_invalid")
        if _four(stones[1 - i % 2]):
            fail(409, "match_over")
        bit = _land(stones[0] | stones[1], x)
        if not bit:
            fail(409, "match_column_full")
        stones[i % 2] |= bit
    return Position(*stones)


def _potential(mine, theirs):
    # Value unblocked four-cell lines, especially threes. A blocked line scores zero.
    weights = (0, 1, 6, 30)
    return sum(weights[(mine & mask).bit_count()] for mask in LINES if not theirs & mask)


def _search(mine, theirs, depth, alpha, beta):
    """Negamax for at most three plies, with a fixed seven-way branching bound."""
    if _four(theirs):
        return -10000 - depth
    if not depth:
        return _potential(mine, theirs) - _potential(theirs, mine)
    best = -20000
    for _, bit in _choices(mine | theirs):
        score = -_search(theirs, mine | bit, depth - 1, -beta, -alpha)
        best = max(best, score)
        alpha = max(alpha, score)
        if alpha >= beta:
            break
    return 0 if best == -20000 else best


def _decide(mine, theirs, actor, winning, threats, seed):
    candidates = list(_choices(mine | theirs))
    if winning:
        return winning[0]
    if threats:
        return threats[0]
    if actor == "rival":
        # The rival looks two plies ahead and varies near-equal continuations.
        rng = Random(f"{seed}:{mine}:{theirs}")
        return max(
            candidates,
            key=lambda item: -_search(theirs, mine | item[1], 1, -20000, 20000) + rng.randrange(13),
        )[0]
    return max(candidates, key=lambda item: -_search(theirs, mine | item[1], 2, -20000, 20000))[0]


def next_move(position, mode, column=None, seed=""):
    if position.done:
        fail(409, "match_over")
    actor = PLAYERS[mode][position.side - 1]
    if (actor == "human") != (column is not None):
        fail(409, "match_wrong_turn")
    mine, theirs = position.first, position.second
    if position.side == 2:
        mine, theirs = theirs, mine
    winning = _wins(mine, theirs)
    threats = _wins(theirs, mine)
    if column is None:
        column = _decide(mine, theirs, actor, winning, threats, seed)
    if type(column) is not int or column not in BASE:
        fail(422, "match_column_invalid")
    bit = _land(mine | theirs, column)
    if not bit:
        fail(409, "match_column_full")
    placed = mine | bit
    dangers = _wins(theirs, placed)
    chances = _wins(placed, theirs)
    if column in winning:
        tactic, reason = "win", "这一步连成四子。"
    elif dangers:
        tactic, reason = "exposed", f"对手下一手可在第 {dangers[0]} 列取胜。"
    elif column in threats:
        tactic, reason = "block", f"堵住对手第 {column} 列的制胜点。"
    elif len(chances) >= 2:
        tactic, reason = (
            "fork",
            f"第 {chances[0]}、{chances[1]} 列都能取胜，对手只能堵一边。",
        )
    elif chances:
        tactic, reason = "attack", f"下一手可以在第 {chances[0]} 列连成四子。"
    else:
        count = sum(bool(mask & bit) and not mask & theirs for mask in LINES)
        tactic = "shape"
        reason = (
            f"经过这里的四格连线中，有 {count} 条还可以争取。"
            if count
            else "经过这里的连线都已被对手挡住。"
        )
    return {
        "column": column,
        "row": (bit.bit_length() - 1) % (HEIGHT + 1) + 1,
        "actor": actor,
        "side": position.side,
        "winning": winning,
        "threats": threats,
        "tactic": tactic,
        "reason": reason,
    }


def _review(moves, line):
    last = moves[-1]
    blocks = sum(m["tactic"] == "block" for m in moves)
    if not line:
        return {
            "turning_point": len(moves),
            "lesson": f"棋盘落满，双方和棋。全局成功封堵了 {blocks} 次。",
        }
    point = len(moves) - 1
    before = moves[-2]
    if before["winning"]:
        insight = f"第 {point} 手若投到第 {before['winning'][0]} 列，{NAMES[before['actor']]}就能直接取胜。"
    elif len(before["threats"]) > 1:
        point -= 1
        insight = f"第 {point} 手形成两个制胜点，下一手已经无法同时防住。"
    elif before["column"] != last["column"]:
        insight = f"第 {point} 手若改在第 {last['column']} 列落子，就能挡住这次进攻。"
    else:
        insight = f"第 {point} 手给第 {last['column']} 列的制胜点垫了一枚棋子。"
    dx, dy = line[1][0] - line[0][0], line[1][1] - line[0][1]
    direction = "斜向" if dx and dy else "横向" if dx else "纵向"
    return {
        "turning_point": point,
        "lesson": insight + f"第 {len(moves)} 手落在第 {last['column']} 列，{direction}连成四子。",
    }


class Start(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["duel", "watch"]


class Revision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=1)


class Turn(Revision):
    column: int | None = Field(None, ge=1, le=WIDTH)


def _check(s):
    prefs = check_enabled(s)
    if "game" not in prefs.activities:
        fail(403, "home_activity_denied")
    return prefs.revision


def _summary(row):
    data = view(row)
    return {
        "id": row.id,
        "mode": data["mode"],
        "revision": row.revision,
        "status": row.status,
        "created_at": row.created_at,
        "count": len(data["moves"]),
        "winner": data.get("winner"),
    }


def _public(row):
    data = view(row)
    pos = observe([m["column"] for m in data["moves"]])
    return {
        **_summary(row),
        "board": pos.board,
        "moves": data["moves"],
        "line": pos.line,
        "turn": PLAYERS[data["mode"]][pos.side - 1] if row.status == "active" else None,
        "review": data.get("review"),
    }


def _cancel(db, s, row):
    _change(row, "cancelled", finished_at=now())
    db.emit(s, "owner", "home.match_stopped", {"id": row.id})


def stop_matches(db, s):
    """Called inside the same owner transaction as a stop or policy change."""
    for row in s.scalars(_rows("home_match", "active")):
        _cancel(db, s, row)


def _advance(db, s, row, column):
    data = view(row)
    moves = data["moves"]
    columns = [m["column"] for m in moves]
    step = next_move(observe(columns), data["mode"], column, row.id)
    moves.append(step)
    pos = observe(columns + [step["column"]])
    if not pos.done:
        _change(row, "active", moves=moves)
        return
    winner = step["actor"] if pos.line else "draw"
    review = _review(moves, pos.line)
    finished = now()
    _change(
        row,
        "completed",
        moves=moves,
        winner=winner,
        review=review,
        finished_at=finished,
    )
    result = NAMES[winner] + "获胜" if pos.line else "和棋"
    game = db.add(
        s,
        "owner",
        "home_activity",
        {
            "activity": "game",
            "action": "match",
            "match_id": row.id,
            "autonomous": False,
            "verification": "game_finished",
            "reason": "应邀下棋" if data["mode"] == "duel" else "应邀自动对局",
            "summary": f"潮汐四连下了 {len(moves)} 手，{result}。",
            "lesson": review["lesson"],
            "finished_at": finished,
        },
        "completed",
    )
    db.emit(s, "owner", "home.activity_finished", {"id": game.id})


def match_routes(home, owner, key):
    def private(response: Response):
        response.headers["Cache-Control"] = "private, no-store"

    router = APIRouter(prefix="/home/matches", dependencies=[Depends(owner), Depends(private)])
    db = home.db

    def command(body, k, op, rid=None):
        request = {"match_command": op, "id": rid, **body.model_dump()}
        # The owner lock serializes settings, stop and play. One bounded search per command.
        with db.tx() as s:
            revision = _check(s)
            cached = home.replay(s, k, request)
            if cached:
                return _public(home.get(s, cached["id"], "home_match"))
            if op == "start":
                if s.scalar(_rows("home_match", "active").limit(1)):
                    fail(409, "match_active")
                row = db.add(
                    s,
                    "owner",
                    "home_match",
                    {
                        "mode": body.mode,
                        "moves": [],
                        "policy_revision": revision,
                    },
                )
            else:
                row = home.get(s, rid, "home_match")
                if row.status != "active" or view(row)["policy_revision"] != revision:
                    fail(409, "match_over")
                if row.revision != body.revision:
                    fail(409, "revision_conflict")
                if op == "stop":
                    _cancel(db, s, row)
                else:
                    _advance(db, s, row, body.column)
            home.remember_result(s, k, request, {"id": row.id})
            if op == "start" or row.status == "completed":
                db.emit(s, "owner", "home.match_changed", {"id": row.id})
            return _public(row)

    @router.get("")
    def listing():
        with db.sessions() as s:
            _check(s)
            return {"matches": [_summary(row) for row in s.scalars(_rows("home_match").limit(12))]}

    @router.get("/{rid}")
    def detail(rid: UUID):
        with db.sessions() as s:
            _check(s)
            return _public(home.get(s, str(rid), "home_match"))

    @router.post("")
    def start(body: Start, k=Depends(key)):
        return command(body, k, "start")

    @router.post("/{rid}/turn")
    def turn(rid: UUID, body: Turn, k=Depends(key)):
        return command(body, k, "turn", str(rid))

    @router.post("/{rid}/stop")
    def stop(rid: UUID, body: Revision, k=Depends(key)):
        return command(body, k, "stop", str(rid))

    return router
