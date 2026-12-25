"""テストケースの入力を 1 つ作るプログラム。サンドボックスの中で、アプリとは別のプロセスとして動く。

generate.py が、このファイルを main.py、作問者のコードを generator.py として置き、標準入力で「種類 番号」を渡す。
作問者のコードは、下の関数を import せずに使える。同じコードでも、種類（kind）によって返る値が変わる:

    min    … 個数も値も最小
    small  … 個数は小さく、値は 0 の近く
    random … 個数も値も範囲全体からランダム
    edge   … 番号の順に、EDGE_PATTERNS のように偏らせる
    max    … 個数も値も最大
    large  … 個数は最大で、値はランダム

種類と番号が同じなら、いつ実行しても同じ入力になる。
"""
import random
import sys
import traceback

kind, no = "random", 1

SMALL_SIZE = 9  # small での個数は「最小 + この数」まで
SMALL_RANGE = 10  # small での値は 0（範囲に無ければ、0 に一番近い値）からこの数以内
EDGE_PATTERNS = (
    "few_max",  # 個数は最小で、値は最大
    "many_min",  # 個数は最大で、値は最小
    "ends",  # ここから下は個数が最大。値は最小か最大（か、その隣）だけ
    "ascending",  # 昇順
    "descending",  # 降順
    "same",  # 全て同じ
)


def size(lo, hi):
    """個数や長さ（N や文字列の長さなど）を lo 以上 hi 以下で決める。"""
    _check_range(lo, hi)
    if kind == "min" or _pattern() == "few_max":
        return lo
    if kind == "small":
        return random.randint(lo, min(hi, lo + SMALL_SIZE))
    return random.randint(lo, hi) if kind == "random" else hi


def num(lo, hi):
    """値（A_i など）を lo 以上 hi 以下で 1 つ決める。"""
    _check_range(lo, hi)
    if kind == "min" or _pattern() == "many_min":
        return lo
    if kind == "max" or _pattern() == "few_max":
        return hi
    if kind == "edge":
        return random.choice((lo, min(lo + 1, hi), max(hi - 1, lo), hi))
    if kind == "small":
        lo, hi = _near_zero(lo, hi, SMALL_RANGE)
    return random.randint(lo, hi)


def nums(n, lo, hi, distinct=False):
    """値を n 個並べたリスト。distinct=True なら、全て違う値にする。"""
    _check_range(lo, hi)
    if distinct:
        return _distinct_nums(n, lo, hi)
    if _pattern() in ("ascending", "descending"):
        return sorted((random.randint(lo, hi) for _ in range(n)), reverse=_pattern() == "descending")
    if _pattern() == "same":
        return [random.randint(lo, hi)] * n
    return [num(lo, hi) for _ in range(n)]


def perm(n):
    """1 以上 n 以下の整数を 1 つずつ並べたリスト（順列）。"""
    p = list(range(1, n + 1))
    if kind == "max" or _pattern() == "descending":
        p.reverse()
    elif _pattern() == "ends":  # 1 つずらした並び
        p = p[1:] + p[:1]
    elif _pattern() == "same":  # 隣どうしを入れ替えた並び
        p[: n // 2 * 2] = [x for i in range(1, n, 2) for x in (i + 1, i)]
    elif kind not in ("min", "edge"):
        random.shuffle(p)
    return p


def string(n, chars="abcdefghijklmnopqrstuvwxyz"):
    """chars に含まれる文字だけを使った、長さ n の文字列。"""
    if not chars:
        raise ValueError("使う文字を 1 種類以上指定してください")
    if kind == "small":  # 同じ文字が何度も出るように、種類を減らす
        chars = chars[:3]
    return "".join(chars[i] for i in nums(n, 0, len(chars) - 1))


def grid(h, w, chars=".#"):
    """h 行 w 列のマス目。1 行ずつの文字列のリスト。"""
    return [string(w, chars) for _ in range(h)]


def tree(n):
    """頂点が 1〜n の木。辺 (u, v) を n - 1 本並べたリスト。max と edge では、一直線や星形などの偏った形にする。"""
    half = (n + 1) // 2
    parents = {
        "path": lambda i: i - 1,  # 一直線
        "star": lambda i: 0,  # 1 つの頂点に全てつながる
        "binary": lambda i: (i - 1) // 2,  # 二分木
        "comb": lambda i: i - 1 if i < half else i - half,  # 一直線の各頂点に、葉が 1 つずつ付く
        "random": lambda i: random.randrange(i),
    }
    shapes = {"many_min": "star", "ends": "comb", "ascending": "path", "descending": "binary"}
    parent = parents["path" if kind == "max" else shapes.get(_pattern(), "random")]
    labels = random.sample(range(1, n + 1), n)
    return _shuffle_edges([(labels[parent(i)], labels[i]) for i in range(1, n)])


def graph(n, m, connected=True):
    """頂点が 1〜n で辺が m 本の単純グラフ（自己ループと多重辺なし）。辺 (u, v) のリスト。"""
    least, most = n - 1 if connected else 0, n * (n - 1) // 2
    if not least <= m <= most:
        raise ValueError(f"頂点が {n} 個のとき、辺の数は {least} 以上 {most} 以下です（指定された数: {m}）")
    edges = {(min(e), max(e)) for e in tree(n)} if connected else set()
    if m > most // 2:  # 辺が多いときは、残りの全ての組から選ぶ
        rest = [(u, v) for u in range(1, n + 1) for v in range(u + 1, n + 1) if (u, v) not in edges]
        edges.update(random.sample(rest, m - len(edges)))
    while len(edges) < m:
        u, v = random.randint(1, n), random.randint(1, n)
        if u != v:
            edges.add((min(u, v), max(u, v)))
    return _shuffle_edges(sorted(edges))


# ---------- ここから下は、作問者のコードからは使わない ----------

HELPERS = (size, num, nums, perm, string, grid, tree, graph)


def _check_range(lo, hi):
    if lo > hi:
        raise ValueError(f"範囲が逆です（{lo} 以上 {hi} 以下）")


def _near_zero(lo, hi, width):
    center = min(max(0, lo), hi)
    return max(lo, center - width), min(hi, center + width)


def _pattern():
    return EDGE_PATTERNS[(no - 1) % len(EDGE_PATTERNS)] if kind == "edge" else None


def _distinct_nums(n, lo, hi):
    if hi - lo + 1 < n:
        raise ValueError(f"{lo} 以上 {hi} 以下の違う値を {n} 個は選べません")
    if kind == "min" or _pattern() == "many_min":
        return list(range(lo, lo + n))
    if kind == "max" or _pattern() == "few_max":
        return list(range(hi, hi - n, -1))
    if _pattern() == "ends":
        low = n // 2
        a = [*range(lo, lo + low), *range(hi - (n - low) + 1, hi + 1)]
        random.shuffle(a)
        return a
    if _pattern() == "same":  # 全て同じにはできないので、連続する値にする
        start = random.randint(lo, hi - n + 1)
        return random.sample(range(start, start + n), n)
    if kind == "small":
        near = _near_zero(lo, hi, max(SMALL_RANGE, n))
        if near[1] - near[0] + 1 >= n:
            lo, hi = near
    a = random.sample(range(lo, hi + 1), n)
    return sorted(a, reverse=_pattern() == "descending") if kind == "edge" else a


def _shuffle_edges(edges):
    random.shuffle(edges)
    return [e if random.random() < 0.5 else e[::-1] for e in edges]


def main():
    global kind, no
    kind, no = sys.stdin.readline().split()
    no = int(no)
    random.seed(f"{kind}_{no}")
    names = {f.__name__: f for f in HELPERS}
    names.update(kind=kind, no=no, random=random, __name__="__main__")
    try:
        with open("generator.py", encoding="utf-8") as f:
            code = compile(f.read(), "generator.py", "exec")
        exec(code, names)
    except SyntaxError as e:
        sys.exit(f"{e.lineno} 行目: SyntaxError: {e.msg}")
    except Exception as e:
        lines = [f for f in traceback.extract_tb(e.__traceback__) if f.filename == "generator.py"]
        where = "".join(f"{f.lineno} 行目: {f.line}\n" for f in lines)
        sys.exit(f"{where}{type(e).__name__}: {e}")


if __name__ == "__main__":
    main()
