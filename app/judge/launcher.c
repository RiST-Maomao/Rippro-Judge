/*
 * 提出コードを実行するための小さなランチャー。
 *
 * Python から直接 fork/exec すると、子プロセスの最大メモリ使用量(ru_maxrss)に
 * Python 本体のメモリが混ざってしまう。そこで「小さなこのプログラム」から fork して
 * 実行し、その子プロセスの使用量を正確に測る。
 *
 * 使い方:
 *   launcher CPU秒 仮想メモリ上限 データ上限 出力サイズ上限 スタック上限 UID GID プロセス数上限 結果ファイル コマンド...
 *   （上限やUID/GIDに -1 を渡すと設定しない）
 *   データ上限(RLIMIT_DATA)は実際に書き込み可能にしたメモリだけを数える。Java / Node.js / Go のように
 *   起動時に大きな仮想メモリを予約する処理系は仮想メモリ上限だと起動できないため、こちらを使う。
 * 結果ファイルには「終了コード シグナル番号 user時間(us) sys時間(us) 最大常駐メモリ(KB)」を書く。
 * SIGTERM を受け取ると、実行中のコマンドを止めて、そこまでの使用量を書く。
 */
#define _GNU_SOURCE
#include <errno.h>
#include <grp.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/resource.h>
#include <sys/time.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

static volatile pid_t child = 0;

static void stop_child(int sig) {
    (void)sig;
    if (child > 0) kill(child, SIGKILL);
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
    if (argc < 11) {
        fprintf(stderr, "usage: launcher CPU AS DATA FSIZE STACK UID GID NPROC RESULT CMD...\n");
        return 2;
    }
    long long cpu = atoll(argv[1]), as = atoll(argv[2]), data = atoll(argv[3]);
    long long fsize = atoll(argv[4]), stack = atoll(argv[5]), nproc = atoll(argv[8]);
    int uid = atoi(argv[6]), gid = atoi(argv[7]);
    const char *result_path = argv[9];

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
        execvp(argv[10], argv + 10);
        perror("exec");
        _exit(127);
    }
    child = pid;
    /* パイプの端を持ったままだと、コマンドが出力を閉じても相手に終わりが伝わらない */
    close(0);
    close(1);

    int status;
    struct rusage ru;
    while (wait4(pid, &status, 0, &ru) < 0) {
        if (errno != EINTR) {
            perror("wait4");
            return 2;
        }
    }
    FILE *f = fopen(result_path, "w");
    if (f == NULL) return 2;
    fprintf(f, "%d %d %ld %ld %ld\n",
            WIFEXITED(status) ? WEXITSTATUS(status) : -1,
            WIFSIGNALED(status) ? WTERMSIG(status) : 0,
            (long)(ru.ru_utime.tv_sec * 1000000L + ru.ru_utime.tv_usec),
            (long)(ru.ru_stime.tv_sec * 1000000L + ru.ru_stime.tv_usec),
            ru.ru_maxrss);
    fclose(f);
    return 0;
}
