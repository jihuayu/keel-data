// Run with: cc -std=c11 -pthread tests/issues/003_blob/fs_migration.c -o /tmp/blob-migration && /tmp/blob-migration
#define _POSIX_C_SOURCE 200809L
#define _DEFAULT_SOURCE
#define _DARWIN_C_SOURCE
#include <assert.h>
#include <fcntl.h>
#include <stdarg.h>

static int migration_openat(int parent, const char *name, int flags, ...);
#define openat migration_openat
#include "../../../x/blob/native/fs.c"
#undef openat

static const char key[] = "legacy";
static const char record[] = ".keel-blob-object-test";
static int migrating_root = -1;
static const char *legacy_path;
static bool migrated;

static int migration_openat(int parent, const char *name, int flags, ...) {
    if (flags & O_CREAT) {
        va_list args;
        va_start(args, flags);
        int mode = va_arg(args, int);
        va_end(args);
        return openat(parent, name, flags, mode);
    }
    int fd = openat(parent, name, flags);
    if (!migrated && parent == migrating_root && strcmp(name, record) == 0) {
        assert(fd < 0 && errno == ENOENT);
        // Publish while the reader still has the initial ENOENT, then move
        // the legacy entry before the reader can look for it.
        assert(renameat(parent, "stage", parent, record) == 0);
        assert(renameat(parent, legacy_path, parent, "moved") == 0);
        migrated = true;
        errno = ENOENT;
    }
    return fd;
}

static void write_fixture(int root, const char *path, const char *contents, size_t length) {
    int fd = openat(root, path, O_WRONLY | O_CREAT | O_EXCL, 0600);
    assert(fd >= 0);
    assert(write(fd, contents, length) == (ssize_t)length);
    assert(close(fd) == 0);
}

static void verify_replacement(bool move_directory) {
    char path[] = "/tmp/keel-blob-migration.XXXXXX";
    assert(mkdtemp(path));
    int root = open(path, O_RDONLY | O_DIRECTORY);
    assert(root >= 0);
    assert(mkdirat(root, key, 0700) == 0);
    const char old[] = "KBL1\0\0\0\0" "00000000000000000000000000000000" "old";
    const char replacement[] = "KBL2\0\0\6\0" "11111111111111111111111111111111" "legacynew";
    write_fixture(root, "legacy/.keel-blob-data", old, sizeof(old) - 1);
    write_fixture(root, "stage", replacement, sizeof(replacement) - 1);

    int64_t snapshot = open_snapshot(root, key, record, NULL);
    assert(snapshot >= 0);
    keel_blob_fs_close_snapshot(snapshot);
    migrating_root = root;
    legacy_path = move_directory ? key : "legacy/.keel-blob-data";
    migrated = false;
    snapshot = open_snapshot(root, key, record, NULL);
    assert(migrated);
    assert(snapshot >= 0);
    blob_file *file = (blob_file *)(intptr_t)snapshot;
    uint8_t out[3];
    assert(file->size == sizeof(out));
    assert(read_at((int)file->fd, file->start, out, sizeof(out), NULL) == sizeof(out));
    assert(memcmp(out, "new", sizeof(out)) == 0);
    keel_blob_fs_close_snapshot(snapshot);
    migrating_root = -1;

    assert(unlinkat(root, record, 0) == 0);
    assert(unlinkat(root, move_directory ? "moved/.keel-blob-data" : "moved", 0) == 0);
    assert(unlinkat(root, move_directory ? "moved" : key, AT_REMOVEDIR) == 0);
    assert(close(root) == 0);
    assert(rmdir(path) == 0);
}

int main(void) {
    verify_replacement(false);
    verify_replacement(true);
}

// The fixture calls the synchronous snapshot helper to control syscall order.
bool keel_task_is_canceled(void) { return false; }
struct keel_cancel_state *keel_task_ambient_cancel(void) { return NULL; }
bool keel_cancel_is_canceled(const struct keel_cancel_state *state) { return state != NULL; }
int32_t keel_crypto_random_bytes(uint8_t *out, size_t count) { (void)out; (void)count; abort(); }
int64_t keel_sync_completion_create(void) { abort(); }
void keel_sync_completion_complete(int64_t completion) { (void)completion; abort(); }
int64_t keel_sync_completion_wait(int64_t completion) { (void)completion; abort(); }
void keel_sync_completion_destroy(int64_t completion) { (void)completion; abort(); }
char *keel_bytes_data(int64_t handle) { (void)handle; abort(); }
void keel_bytes_destroy(int64_t handle) { (void)handle; abort(); }
