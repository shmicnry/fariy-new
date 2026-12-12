"""Two replayable ways to solve the same short, local, single-player board."""

from random import Random

_WIDTH = 6
_NAMES = {"greedy": "先消最大块", "lookahead": "多看一步"}


def _groups(board):
    """Enumerate legal moves in stable (column, row) order, including ties."""
    seen = set()
    for x in range(_WIDTH):
        for y in range(_WIDTH):
            color = board[y][x]
            if not color or (x, y) in seen:
                continue
            group = [(x, y)]
            seen.add((x, y))
            for i, j in group:
                for a, b in ((i - 1, j), (i + 1, j), (i, j - 1), (i, j + 1)):
                    if (
                        0 <= a < _WIDTH
                        and 0 <= b < _WIDTH
                        and (a, b) not in seen
                        and board[b][a] == color
                    ):
                        group.append((a, b))
                        seen.add((a, b))
            if len(group) >= 2:
                yield group


def _clear(board, group):
    result = [row[:] for row in board]
    for x, y in group:
        result[y][x] = 0
    for x in {point[0] for point in group}:
        values = [row[x] for row in result if row[x]]
        for row in reversed(result):
            row[x] = values.pop() if values else 0
    return result


def _two_move_score(board, group):
    # Score only the next legal move after gravity, breaking ties by immediate gain.
    following = max((len(other) for other in _groups(_clear(board, group))), default=0)
    return len(group) ** 2 + following**2, len(group)


def _run(board, strategy):
    # Each move consumes at least two cells. No game or search exceeds 18 moves.
    trace = []
    score = 0
    while True:
        key = (
            len
            if strategy == "greedy"
            else lambda group, current=board: _two_move_score(current, group)
        )
        selected = max(_groups(board), key=key, default=None)
        if not selected:
            return {"score": score, "moves": len(trace), "finish": board, "trace": trace}
        trace.append([*selected[0], len(selected)])
        score += len(selected) ** 2
        board = _clear(board, selected)


def play(seed, previous_best=0, preferred=None):
    """Compare complete runs on one board. Past preference only settles a tie."""
    rng = Random(seed)
    initial = [[rng.randint(1, 4) for _ in range(_WIDTH)] for _ in range(_WIDTH)]
    initial[0][:2] = [1, 1]
    runs = {strategy: _run(initial, strategy) for strategy in _NAMES}
    scores = {strategy: result["score"] for strategy, result in runs.items()}
    tied = scores["greedy"] == scores["lookahead"]
    used_preference = tied and preferred in _NAMES
    strategy = preferred if used_preference else max(scores, key=scores.get)
    summary = f"同一开局，先消最大块得 {scores['greedy']} 分，多看一步得 {scores['lookahead']} 分。"
    if tied:
        summary += f"本局同分，{'沿用上次的' if used_preference else '选用'}「{_NAMES[strategy]}」。"
    else:
        difference = abs(scores["lookahead"] - scores["greedy"])
        summary += f"本局「{_NAMES[strategy]}」多得 {difference} 分。"
    return {
        **runs[strategy],
        "start": initial,
        "best": max(previous_best, scores[strategy]),
        "strategy": strategy,
        "lesson": {
            "scores": scores,
            "gain": scores[strategy] - scores["greedy"],
            "used_preference": used_preference,
            "summary": summary,
        },
    }
