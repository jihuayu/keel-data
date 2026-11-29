#include <stdbool.h>
#include <stdint.h>

#if defined(__APPLE__) || defined(__linux__)
#include <errno.h>
#include <sys/socket.h>
#include <time.h>

extern void keel_task_cancel_current(void);
extern uint64_t keel_monotonic_now_ns(void);

// The fixture runs the armed task on an isolated single-carrier manager.
static _Thread_local bool armed;
static _Thread_local uint64_t deadline;

bool dwu086_write_faults_available(void) { return true; }

void dwu086_arm_write_fault(int64_t deadline_ns) {
    armed = true;
    deadline = (uint64_t)deadline_ns;
}

ssize_t send(int fd, const void *data, size_t length, int flags) {
    if (!armed) return sendto(fd, data, length, flags, NULL, 0);
    armed = false;

    // Interrupt the real TLS transfer at its first socket write. OpenSSL
    // sees a blocked BIO and the runtime sees the timeout or cancellation.
    if (deadline) {
        uint64_t now;
        while ((now = keel_monotonic_now_ns()) < deadline) {
            uint64_t remaining = deadline - now;
            struct timespec pause = {remaining / 1000000000, remaining % 1000000000};
            nanosleep(&pause, NULL);
        }
    } else {
        keel_task_cancel_current();
    }
    errno = EWOULDBLOCK;
    return -1;
}
#else
bool dwu086_write_faults_available(void) { return false; }
void dwu086_arm_write_fault(int64_t deadline_ns) { (void)deadline_ns; }
#endif
