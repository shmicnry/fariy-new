"""Check both strategies against the same board, independently replaying recorded moves."""

import pytest
from fairy.home_game import play


def replay(board, trace):
    # Follow only the recorded taps. This verifier never asks the solver to choose.
    board = [row[:] for row in board]
    score = 0
    for x, y, size in trace:
        color = board[y][x]
        assert color and size >= 2
        stack, cleared = [(x, y)], 0
        while stack:
            i, j = stack.pop()
            if 0 <= i < 6 and 0 <= j < 6 and board[j][i] == color:
                board[j][i] = 0
                cleared += 1
                stack.extend([(i - 1, j), (i + 1, j), (i, j - 1), (i, j + 1)])
        assert cleared == size
        score += cleared**2
        for i in range(6):
            survivors = [row[i] for row in board if row[i]]
            for row in reversed(board):
                row[i] = survivors.pop() if survivors else 0

    for y, row in enumerate(board):
        for x, value in enumerate(row):
            if value:
                assert x == 0 or value != row[x - 1]
                assert y == 0 or value != board[y - 1][x]
    return score, board


@pytest.mark.parametrize(
    "seed,baseline",
    [
        (0, 68),
        (1, 106),
        (2, 107),
        (3, 120),
        (4, 154),
        ("fairy", 163),
        ("花园", 150),
    ],
)
def test_original_greedy_scores_and_replayable_result(seed, baseline):
    game = play(seed, previous_best=2000)
    assert game == play(seed, previous_best=2000)
    assert game["best"] == 2000
    assert len(game["start"]) == 6 and all(len(row) == 6 for row in game["start"])
    assert game["moves"] == len(game["trace"]) and 1 <= game["moves"] <= 18
    assert replay(game["start"], game["trace"]) == (game["score"], game["finish"])
    lesson = game["lesson"]
    assert set(lesson["scores"]) == {"greedy", "lookahead"}
    assert lesson["scores"]["greedy"] == baseline
    assert game["score"] == max(lesson["scores"].values()) == lesson["scores"][game["strategy"]]
    assert lesson["gain"] == game["score"] - baseline >= 0
    assert all(str(score) in lesson["summary"] for score in lesson["scores"].values())


def test_comparison_records_real_wins_losses_and_ties_without_overriding_a_better_run():
    outcomes = set()
    for seed in range(50):
        game = play(seed)
        scores = game["lesson"]["scores"]
        if scores["greedy"] == scores["lookahead"]:
            outcomes.add("tie")
            assert game["strategy"] == "greedy"
            assert not game["lesson"]["used_preference"]
            assert play(seed, preferred="unknown") == game
            chosen = play(seed, preferred="lookahead")
            assert chosen["strategy"] == "lookahead"
            assert chosen["lesson"]["used_preference"]
            assert chosen["lesson"]["gain"] == 0
            assert chosen["start"] == game["start"]
            assert replay(chosen["start"], chosen["trace"]) == (chosen["score"], chosen["finish"])
        else:
            winner = max(scores, key=scores.get)
            outcomes.add(winner)
            assert game["strategy"] == winner
            assert play(seed, preferred=min(scores, key=scores.get)) == game
        assert game["best"] == game["score"]
    assert outcomes == {"greedy", "lookahead", "tie"}
