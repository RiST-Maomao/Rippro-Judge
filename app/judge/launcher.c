/*
 * 提出コードを実行するための小さなランチャー。
 *
 * Python から直接 fork/exec すると、子プロセスの最大メモリ使用量(ru_maxrss)に
 * Python 本体のメモリが混ざってしまう。そこで「小さなこのプログラム」から fork して
 * 実行し、その子プロセスの使用量を正確に測る。
 *
 * 使い方:
 *   launcher CPU秒 仮想メモリ上限 データ上限 常駐メモリ上限(KB) 出力サイズ上限 スタック上限 UID GID プロセス数上限 結果ファイル コマンド...
 *   （上限やUID/GIDに -1 を渡すと設定しない）
 *   データ上限(RLIMIT_DATA)は実際に書き込み可能にしたメモリだけを数える。Java / Node.js / Go のように
 *   起動時に大きな仮想メモリを予約する処理系は仮想メモリ上限だと起動できないため、こちらを使う。
 *   常駐メモリ上限を超えたら、その場でコマンドを止める。Java / Node.js には上の 2 つをかけられないので、
 *   これが無いと、1 つの提出がサーバーのメモリを使い切って、アプリごと落ちる。
 * 結果ファイルには「終了コード シグナル番号 user時間(us) sys時間(us) 最大常駐メモリ(KB)」を書く。
 * SIGTERM を受け取ると、実行中のコマンドを止めて、そこまでの使用量を書く。
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <grp.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/time.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static volatile pid_t child = 0;

static void stop_child(int sig) {
    (void)sig;
    if (child > 0) kill(child, SIGKILL);
}

/* 今使っている常駐メモリ(KB)。statm は /proc/PID/statm を開いたもの（2 番目の数がページ数） */
static long rss_kb(int statm) {
    char buf[128];
    ssize_t n = pread(statm, buf, sizeof buf - 1, 0);
    if (n <= 0) return 0;
    buf[n] = '\0';
    char *resident = strchr(buf, ' ');
    return resident == NULL ? 0 : atol(resident) * (sysconf(_SC_PAGESIZE) / 1024);
}

/* コマンドと同じユーザーになってから止める。コンテナによっては、root でも別ユーザーのプロセスを止められない */
static void kill_as(int uid, int gid, pid_t pid) {
    pid_t killer = fork();
    if (killer == 0) {
        if (gid >= 0 && (setgroups(0, NULL) != 0 || setgid((gid_t)gid) != 0)) _exit(1);
        if (uid >= 0 && setuid((uid_t)uid) != 0) _exit(1);
        _exit(kill(pid, SIGKILL) != 0);
    }
    while (killer > 0 && waitpid(killer, NULL, 0) < 0 && errno == EINTR) {
    }
}

static void set_limit(int resource, long long soft, long long hard, int required) {
    if (soft < 0) return;
    struct rlimit r = {(rlim_t)soft, (rlim_t)hard};
    if (setrlimit(resource, &r) != 0 && required) {
        perror("setrlimit");
        _exit(127);
    }
}

int main(int argc, char **argv) {
    if (argc < 12) {
        fprintf(stderr, "usage: launcher CPU AS DATA RSS FSIZE STACK UID GID NPROC RESULT CMD...\n");
        return 2;
    }
    long long cpu = atoll(argv[1]), as = atoll(argv[2]), data = atoll(argv[3]);
    long rss = atol(argv[4]);
    long long fsize = atoll(argv[5]), stack = atoll(argv[6]), nproc = atoll(argv[9]);
    int uid = atoi(argv[7]), gid = atoi(argv[8]);
    const char *result_path = argv[10];

    signal(SIGTERM, stop_child);
    pid_t pid = fork();
    if (pid < 0) {
        perror("fork");
        return 2;
    }
    if (pid == 0) {
        set_limit(RLIMIT_CORE, 0, 0, 1);
        set_limit(RLIMIT_FSIZE, fsize, fsize, 1);
        set_limit(RLIMIT_CPU, cpu, cpu + 1, 1);
        set_limit(RLIMIT_AS, as, as, 1);
        set_limit(RLIMIT_DATA, data, data, 1);
        set_limit(RLIMIT_STACK, stack, stack, 0); /* 深い再帰用。失敗しても続行 */
        if (gid >= 0 && (setgroups(0, NULL) != 0 || setgid((gid_t)gid) != 0)) {
            perror("setgid");
            _exit(127);
        }
        if (uid >= 0) {
            if (setuid((uid_t)uid) != 0) {
                perror("setuid");
                _exit(127);
            }
            set_limit(RLIMIT_NPROC, nproc, nproc, 1);
        }
        execvp(argv[11], argv + 11);
        perror("exec");
        _exit(127);
    }
    child = pid;
    /* パイプの端を持ったままだと、コマンドが出力を閉じても相手に終わりが伝わらない */
    close(0);
    close(1);

    int statm = -1; /* 開いている間だけ、メモリを見張る */
    if (rss >= 0) {
        char path[64];
        snprintf(path, sizeof path, "/proc/%d/statm", (int)pid);
        statm = open(path, O_RDONLY | O_CLOEXEC);
    }
    const struct timespec tick = {0, 2 * 1000 * 1000};
    long used = 0;
    int status;
    struct rusage ru;
    pid_t done;
    while ((done = wait4(pid, &status, statm >= 0 ? WNOHANG : 0, &ru)) <= 0) {
        if (done < 0 && errno != EINTR) {
            perror("wait4");
            return 2;
        }
        if (statm < 0) continue;
        used = rss_kb(statm);
        if (used > rss) {
            kill_as(uid, gid, pid);
            close(statm);
            statm = -1; /* あとは終わるのを待つだけ */
        } else {
            nanosleep(&tick, NULL);
        }
    }
    FILE *f = fopen(result_path, "w");
    if (f == NULL) return 2;
    fprintf(f, "%d %d %ld %ld %ld\n",
            WIFEXITED(status) ? WEXITSTATUS(status) : -1,
            WIFSIGNALED(status) ? WTERMSIG(status) : 0,
            (long)(ru.ru_utime.tv_sec * 1000000L + ru.ru_utime.tv_usec),
            (long)(ru.ru_stime.tv_sec * 1000000L + ru.ru_stime.tv_usec),
            ru.ru_maxrss > used ? ru.ru_maxrss : used);
    fclose(f);
    return 0;
}
