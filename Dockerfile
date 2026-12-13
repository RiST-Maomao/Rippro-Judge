# 公式 GCC イメージ（Debian ベース）に Python を入れて、Web アプリとジャッジを 1 コンテナで動かす。
FROM gcc:15.2.0

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-venv \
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

WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app

# アプリ本体は root で動かす（提出コードを judge ユーザーに切り替えて実行するため）。
# ワーカーは必ず 1 つ。Render は PORT 環境変数でポートを渡してくる。
EXPOSE 10000
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-10000} --workers 1 --proxy-headers --forwarded-allow-ips='*'"]
