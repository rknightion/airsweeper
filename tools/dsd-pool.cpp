// SPDX-License-Identifier: ISC
// A loaded, single-threaded DSD-FME parent. Only its COW child ever touches
// decoder state. This also isolates upstream calls to exit() and signal().
#include <cerrno>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <signal.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>

extern "C" int dsd_core_main(int, char **);

static void decode(int dir, char **argv, int argc, pid_t server) {
  if (prctl(PR_SET_PDEATHSIG, SIGKILL) || getppid() != server || fchdir(dir))
    _exit(125);
  close(dir);
  close(0);
  char *cwd = getcwd(nullptr, 0);
  if (!cwd || open("/dev/null", O_RDONLY) != 0 ||
      !freopen("diagnostics", "w", stdout) || dup2(1, 2) < 0 ||
      setenv("HOME", cwd, 1) || setenv("XDG_CONFIG_HOME", cwd, 1))
    _exit(125);
  std::free(cwd);
  std::exit(dsd_core_main(argc, argv));
}

int main() {
  const rlimit none = {0, 0};
  if (setrlimit(RLIMIT_CORE, &none) || prctl(PR_SET_PDEATHSIG, SIGKILL))
    return 1;
  const pid_t server = getpid();
  for (;;) {
    char packet[4096];
    iovec io{packet, sizeof(packet)};
    alignas(cmsghdr) char control[CMSG_SPACE(sizeof(int))] = {};
    msghdr msg{};
    msg.msg_iov = &io;
    msg.msg_iovlen = 1;
    msg.msg_control = control;
    msg.msg_controllen = sizeof(control);
    auto n = recvmsg(0, &msg, 0);
    if (n == 0)
      return 0;
    auto c = CMSG_FIRSTHDR(&msg);
    if (n < 1 || (msg.msg_flags & (MSG_CTRUNC | MSG_TRUNC)) ||
        packet[n - 1] != '\0' || !c ||
        c->cmsg_level != SOL_SOCKET || c->cmsg_type != SCM_RIGHTS ||
        c->cmsg_len != CMSG_LEN(sizeof(int)))
      return 2;
    char *argv[64] = {};
    int argc = 0;
    for (char *arg = packet; arg < packet + n; arg += std::strlen(arg) + 1) {
      if (argc == 63 || !*arg)
        return 2;
      argv[argc++] = arg;
    }
    if (!argc || std::strcmp(argv[0], "dsd-fme") != 0)
      return 2;
    int dir;
    std::memcpy(&dir, CMSG_DATA(c), sizeof(dir));
    auto child = fork();
    if (child == 0)
      decode(dir, argv, argc, server);
    close(dir);
    int code = 0;
    pid_t done;
    do {
      done = child > 0 ? waitpid(child, &code, 0) : -1;
    } while (child > 0 && done < 0 && errno == EINTR);
    char result = (done > 0 && WIFEXITED(code)) ? WEXITSTATUS(code) : 125;
    if (send(0, &result, 1, MSG_NOSIGNAL) != 1)
      return 3;
  }
}
