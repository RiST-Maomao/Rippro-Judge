# 公式 GCC イメージ（Debian ベース）に Python を入れて、Web アプリとジャッジを 1 コンテナで動かす。
FROM gcc:15.2.0

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# 提出言語の処理系（C / C++ は元のイメージの GCC を使う）
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        python3 python3-venv pypy3 default-jdk-headless rustc golang-go nodejs \
    && rm -rf /var/lib/apt/lists/* \
    && python3 -m venv /opt/venv \
    # 提出コードを実行するための権限の無いユーザー
    && useradd --system --no-create-home --shell /usr/sbin/nologin judge

ENV PATH=/opt/venv/bin:$PATH

# 提出コードのコンパイルフラグ。PCH はこれと同じフラグで作る必要がある。
ENV CXX=g++ \
    CXX_FLAGS="-std=gnu++23 -O2 -DONLINE_JUDGE" \
    CPP_LABEL="C++ (GCC 15.2.0)" \
    PCH_INCLUDE_DIR=/opt/pch \
    TESTLIB_DIR=/opt/testlib \
    SANDBOX_USER=judge

# 特別ジャッジ（判定プログラム）で #include "testlib.h" を使えるようにする（MIT ライセンス）
ARG TESTLIB_VERSION=0.9.41
RUN mkdir -p /opt/testlib \
    && curl -fsSL "https://raw.githubusercontent.com/MikeMirzayanov/testlib/${TESTLIB_VERSION}/testlib.h" -o /opt/testlib/testlib.h \
    && chmod -R a+rX /opt/testlib

# bits/stdc++.h のプリコンパイル済みヘッダを作る（CPU の少ない環境でコンパイル時間を大幅に短縮する）。
RUN HDR="$(find /usr/local/include/c++ -path '*/bits/stdc++.h' | head -n 1)" \
    && mkdir -p /opt/pch/bits \
    && cp "$HDR" /opt/pch/bits/stdc++.h \
    && g++ $CXX_FLAGS -x c++-header /opt/pch/bits/stdc++.h -o /opt/pch/bits/stdc++.h.gch \
    && chmod -R a+rX /opt/pch

# Go の標準ライブラリを事前にビルドしておく（0.1 CPU の環境では提出ごとにビルドすると数分かかるため）。
# 提出のコンパイル時はこれを作業ディレクトリに複製して使う。環境変数は languages.py と合わせること。
# 元のイメージにある gccgo 版の go は先に消す。残すと、apt で入れた公式の Go より先に使われ、
# できたプログラムが採点時のメモリ制限の下で起動できない（Go の提出が全て RE になる）。
RUN rm -f /usr/local/bin/go /usr/local/bin/gofmt \
    && mkdir -p /tmp/gowarm \
    && printf 'package main\n\nimport (\n\t_ "bufio"\n\t_ "container/heap"\n\t_ "container/list"\n\t_ "fmt"\n\t_ "math"\n\t_ "math/big"\n\t_ "os"\n\t_ "sort"\n\t_ "strconv"\n\t_ "strings"\n)\n\nfunc main() {}\n' > /tmp/gowarm/main.go \
    && cd /tmp/gowarm \
    && GOCACHE=/opt/gocache GOPATH=/tmp/gowarm/gopath GO111MODULE=off GOPROXY=off GOTOOLCHAIN=local \
       CGO_ENABLED=0 GOFLAGS=-trimpath go build -o main main.go \
    && chmod -R a+rX /opt/gocache \
    && cd / && rm -rf /tmp/gowarm

# 言語のバージョン（提出画面の言語名に表示する）
RUN printf '{"c": "%s", "python": "%s", "pypy": "%s", "java": "%s", "rust": "%s", "go": "%s", "javascript": "%s"}\n' \
        "$(gcc -dumpfullversion)" \
        "$(python3 -c 'import platform; print(platform.python_version())')" \
        "$(pypy3 -c 'import sys; print(".".join(map(str, sys.pypy_version_info[:3])))')" \
        "$(javac -version 2>&1 | awk '{print $2}')" \
        "$(rustc --version | awk '{print $2}')" \
        "$(go version | awk '{print $3}' | sed 's/^go//')" \
        "$(node --version | sed 's/^v//')" \
        > /opt/lang-versions.json \
    && cat /opt/lang-versions.json

WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 提出コードを実行するユーザー judge の番号を、自動で付いた 999 から、ほかで使われていなさそうなものに変える。
# プロセス数の上限（RLIMIT_NPROC）には、同じマシンで動く他人のコンテナの、同じ番号のユーザーの分も数えられる。
# 999 はよく使われるので、上限に届いてスレッドを作れず、Go と JavaScript が全て RE になることがある。
# （上の useradd の行で決めると、処理系を全部入れ直すことになるので、ここで変える）
RUN usermod --uid 47291 judge

COPY app ./app

# アプリ本体は root で動かす（提出コードを judge ユーザーに切り替えて実行するため）。
# ワーカーは必ず 1 つ。Render は PORT 環境変数でポートを渡してくる。
EXPOSE 10000
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-10000} --workers 1 --proxy-headers --forwarded-allow-ips='*'"]
