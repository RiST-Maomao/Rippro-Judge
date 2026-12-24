"""順位表の計算。

ルール:
  - コンテスト時間内（開始〜終了）の提出のみ数える（時間外の提出は順位表を更新しない）。
  - 問題ごとに最初の AC で、その問題の点数を加算する。
  - AC するまでの誤答（WA / RE / TLE / MLE）の数を記録する。CE と IE は数えない。
  - タイム = 最後に AC した時刻（開始からの経過秒）+ ペナルティ分 × AC した問題の誤答数の合計
    （AC していない問題の誤答はペナルティにならない）
  - 順位は「合計点の降順 → タイムの昇順」。
  - 凍結中は、凍結後の提出を回数だけ数えて結果は使わない（hide_after）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from .contest import list_problems
from .models import AC, NO_PENALTY_STATUSES, PENDING_STATUSES, Contest, Problem, Submission, Team


@dataclass
class Cell:
    solved: bool = False
    elapsed: float | None = None  # 開始から AC までの秒数
    wrong: int = 0  # AC 前の誤答数（AC していなければ現時点までの誤答数）
    pending: bool = False
    hidden: int = 0  # 凍結後の提出数（結果は見せない）


@dataclass
class Row:
    team: Team
    rank: int = 0
    score: int = 0
    last_ac: float | None = None  # 最後に AC した経過秒
    penalty_count: int = 0  # AC した問題の誤答数の合計
    penalty_seconds: int = 0
    cells: dict[int, Cell] = field(default_factory=dict)

    @property
    def solved_count(self) -> int:
        return sum(1 for c in self.cells.values() if c.solved)

    @property
    def total_time(self) -> float | None:
        """ペナルティ込みのタイム（AC が無ければ None）。"""
        if self.last_ac is None:
            return None
        return self.last_ac + self.penalty_seconds


def compute_standings(
    db: Session, contest: Contest, hide_after: datetime | None = None,
) -> tuple[list[Problem], list[Row]]:
    """順位表を計算する。hide_after を渡すと、その時刻以降の提出の結果を伏せる（凍結）。"""
    problems = list_problems(db, contest.id)
    points = {p.id: p.points for p in problems}
    penalty_sec = max(0, contest.penalty_minutes or 0) * 60
    team_q = select(Team).where(Team.contest_id == contest.id).order_by(Team.id)
    if contest.end_at is not None:  # 終了後に練習のために作られたチームは載せない
        team_q = team_q.where(Team.created_at < contest.end_at)
    teams = list(db.scalars(team_q))
    rows = {t.id: Row(team=t, cells={p.id: Cell() for p in problems}) for t in teams}

    q = select(
        Submission.team_id, Submission.problem_id, Submission.status, Submission.submitted_at
    ).where(Submission.problem_id.in_(list(points))).order_by(
        Submission.submitted_at, Submission.id
    )
    if contest.start_at is not None:
        q = q.where(Submission.submitted_at >= contest.start_at)
    if contest.end_at is not None:
        q = q.where(Submission.submitted_at < contest.end_at)

    for team_id, problem_id, status, submitted_at in db.execute(q):
        row = rows.get(team_id)
        if row is None or problem_id not in row.cells:
            continue
        cell = row.cells[problem_id]
        if cell.solved:
            continue
        if hide_after is not None and submitted_at >= hide_after:
            cell.hidden += 1
        elif status in PENDING_STATUSES:
            cell.pending = True
        elif status == AC:
            cell.solved = True
            if contest.start_at is not None:
                cell.elapsed = (submitted_at - contest.start_at).total_seconds()
        elif status not in NO_PENALTY_STATUSES:
            cell.wrong += 1

    for row in rows.values():
        for pid, cell in row.cells.items():
            if cell.solved:
                row.score += points[pid]
                row.penalty_count += cell.wrong
                if cell.elapsed is not None:
                    row.last_ac = max(row.last_ac or 0.0, cell.elapsed)
        row.penalty_seconds = row.penalty_count * penalty_sec

    def sort_key(r: Row):
        return (-r.score, r.total_time if r.total_time is not None else 0.0)

    ordered = sorted(rows.values(), key=lambda r: (*sort_key(r), r.team.id))
    prev_key = None
    for i, row in enumerate(ordered, start=1):
        key = sort_key(row)
        row.rank = ordered[i - 2].rank if key == prev_key else i
        prev_key = key
    return problems, ordered
