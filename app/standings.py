"""順位表の計算。

ルール:
  - コンテスト時間内（開始〜終了）の提出のみ数える。
  - 問題ごとに最初の AC で、その問題の点数を加算する。
  - 順位は「合計点の降順 → 最後に AC した時刻（開始からの経過時間）の昇順」。
  - CE と IE は誤答数に数えない（ペナルティは現状なし。表示のみ）。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from .contest import get_contest, list_problems
from .models import AC, CE, IE, PENDING_STATUSES, Problem, Submission, Team


@dataclass
class Cell:
    solved: bool = False
    elapsed: float | None = None  # 開始から AC までの秒数
    wrong: int = 0  # AC 前の誤答数
    pending: bool = False


@dataclass
class Row:
    team: Team
    rank: int = 0
    score: int = 0
    last_ac: float | None = None
    cells: dict[int, Cell] = field(default_factory=dict)

    @property
    def solved_count(self) -> int:
        return sum(1 for c in self.cells.values() if c.solved)


def compute_standings(db: Session) -> tuple[list[Problem], list[Row]]:
    contest = get_contest(db)
    problems = list_problems(db)
    points = {p.id: p.points for p in problems}
    teams = list(db.scalars(select(Team).order_by(Team.id)))
    rows = {t.id: Row(team=t, cells={p.id: Cell() for p in problems}) for t in teams}

    q = select(
        Submission.team_id, Submission.problem_id, Submission.status, Submission.submitted_at
    ).order_by(Submission.submitted_at, Submission.id)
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
        if status in PENDING_STATUSES:
            cell.pending = True
        elif status == AC:
            cell.solved = True
            if contest.start_at is not None:
                cell.elapsed = (submitted_at - contest.start_at).total_seconds()
        elif status not in (CE, IE):
            cell.wrong += 1

    for row in rows.values():
        for pid, cell in row.cells.items():
            if cell.solved:
                row.score += points[pid]
                if cell.elapsed is not None:
                    row.last_ac = max(row.last_ac or 0.0, cell.elapsed)

    ordered = sorted(rows.values(), key=lambda r: (-r.score, r.last_ac or 0.0, r.team.id))
    prev_key = None
    for i, row in enumerate(ordered, start=1):
        key = (row.score, row.last_ac)
        row.rank = ordered[i - 2].rank if key == prev_key else i
        prev_key = key
    return problems, ordered
