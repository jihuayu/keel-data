#define _POSIX_C_SOURCE 200809L
#define _DEFAULT_SOURCE
#define _DARWIN_C_SOURCE

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

extern int32_t keel_crypto_random_bytes(uint8_t *out, size_t count);
struct keel_cancel_state;
extern bool keel_task_is_canceled(void);
extern struct keel_cancel_state *keel_task_ambient_cancel(void);
extern bool keel_cancel_is_canceled(const struct keel_cancel_state *state);

enum {
    BLOB_NOT_FOUND = -1,
    BLOB_PRECONDITION = -2,
    BLOB_DENIED = -3,
    BLOB_CORRUPT = -4,
    BLOB_CANCELED = -5,
    BLOB_LOCK_BUSY = -6,
    ETAG_BYTES = 32,
    HEADER_BYTES = 8 + ETAG_BYTES,
    MAX_TYPE_BYTES = 65535,
    MAX_KEY_BYTES = 4095,
    CHUNK_BYTES = 4096,
};

static const char object_name[] = ".keel-blob-data";
static const char record_prefix[] = ".keel-blob-object-";
static const uint8_t legacy_magic[] = {'K', 'B', 'L', '1'};
static const uint8_t magic[] = {'K', 'B', 'L', '2'};

typedef struct {
    int64_t fd;
    int64_t start;
    size_t key_length;
    uint8_t etag[ETAG_BYTES];
} blob_file;

// Calls consume this scratch on the same worker before the next suspend point.
static _Thread_local uint8_t read_chunk[CHUNK_BYTES];

typedef struct {
    int root;
    int fd;
    char *key;
    char *destination;
    char name[sizeof(".keel-blob-stage-") + ETAG_BYTES];
    uint8_t etag[ETAG_BYTES];
} blob_stage;

static int map_error(int error) {
    switch (error) {
        case ENOENT: return BLOB_NOT_FOUND;
        case EPERM: case EACCES: case EROFS: case ELOOP: case ENOTDIR:
        case ENAMETOOLONG: return BLOB_DENIED;
        default: return BLOB_CORRUPT;
    }
}

static bool blob_canceled(void) {
    return keel_task_is_canceled() || keel_cancel_is_canceled(keel_task_ambient_cancel());
}

static int make_etag(uint8_t out[ETAG_BYTES]) {
    static const char digits[] = "0123456789abcdef";
    uint8_t random[ETAG_BYTES / 2];
    if (keel_crypto_random_bytes(random, sizeof(random)) != 0) return BLOB_CORRUPT;
    for (size_t i = 0; i < sizeof(random); ++i) {
        out[2 * i] = (uint8_t)digits[random[i] >> 4];
        out[2 * i + 1] = (uint8_t)digits[random[i] & 15];
    }
    return 0;
}

static int64_t read_at(int fd, int64_t offset, uint8_t *out, int64_t count) {
    int64_t done = 0;
    while (done < count) {
        if (blob_canceled()) return BLOB_CANCELED;
        size_t request = (uint64_t)(count - done) > (1U << 20)
            ? (1U << 20) : (size_t)(count - done);
        ssize_t n = pread(fd, out + done, request, (off_t)(offset + done));
        if (n < 0 && errno == EINTR) continue;
        if (n < 0) return map_error(errno);
        if (n == 0) break;
        done += n;
    }
    return done;
}

static int write_all(int fd, const uint8_t *data, int64_t count) {
    int64_t done = 0;
    while (done < count) {
        if (blob_canceled()) return BLOB_CANCELED;
        size_t request = (uint64_t)(count - done) > (1U << 20)
            ? (1U << 20) : (size_t)(count - done);
        ssize_t n = write(fd, data + done, request);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0) return map_error(errno);
        if (n == 0) return BLOB_CORRUPT;
        done += n;
    }
    return 0;
}

static int open_directory(int parent, const char *component) {
    int fd = openat(parent, component, O_RDONLY | O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW);
    return fd < 0 ? map_error(errno) : fd;
}

int64_t keel_blob_fs_open_dir(int64_t parent, const char *name);

// Legacy names must match the bytes in the directory entry even on volumes
// that fold case or normalize Unicode during path lookup.
static int open_legacy_component(int parent, const char *name) {
    struct stat st;
    if (fstatat(parent, name, &st, AT_SYMLINK_NOFOLLOW) != 0) return map_error(errno);
    int64_t handle = keel_blob_fs_open_dir(parent, ".");
    if (handle < 0) return (int)handle;
    DIR *dir = (DIR *)(intptr_t)handle;
    int fd = BLOB_NOT_FOUND;
    for (;;) {
        errno = 0;
        struct dirent *entry = readdir(dir);
        if (!entry) {
            if (errno != 0) fd = map_error(errno);
            break;
        }
        if (strcmp(entry->d_name, name) == 0) {
            fd = open_directory(parent, name);
            break;
        }
    }
    closedir(dir);
    return fd;
}

static int open_legacy_key(int root, const char *key) {
    int fd = open_directory(root, ".");
    while (fd >= 0 && *key != '\0') {
        const char *slash = strchr(key, '/');
        size_t length = slash ? (size_t)(slash - key) : strlen(key);
        char name[256];
        if (length == 0 || length >= sizeof(name)) {
            close(fd);
            return BLOB_DENIED;
        }
        memcpy(name, key, length);
        name[length] = '\0';
        int child = open_legacy_component(fd, name);
        close(fd);
        fd = child;
        if (!slash) break;
        key = slash + 1;
    }
    return fd;
}

static blob_file open_object(int parent, const char *name, bool legacy) {
    blob_file file = {0};
    int fd = openat(parent, name, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
    if (fd < 0) {
        file.fd = map_error(errno);
        return file;
    }
    struct stat st;
    uint8_t header[HEADER_BYTES];
    if (fstat(fd, &st) < 0) {
        file.fd = map_error(errno);
    } else if (!S_ISREG(st.st_mode) || st.st_nlink > 1) {
        file.fd = BLOB_DENIED;
    } else {
        int64_t count = read_at(fd, 0, header, HEADER_BYTES);
        const uint8_t *version = legacy ? legacy_magic : magic;
        if (count != HEADER_BYTES || memcmp(header, version, sizeof(magic)) != 0) {
            file.fd = count < 0 ? count : BLOB_CORRUPT;
            close(fd);
            return file;
        }
        size_t length = (size_t)header[4] | ((size_t)header[5] << 8);
        size_t key_length = (size_t)header[6] | ((size_t)header[7] << 8);
        int64_t start = HEADER_BYTES + (int64_t)(key_length + length);
        if ((legacy ? key_length == 0 : key_length > 0 && key_length <= MAX_KEY_BYTES) &&
            st.st_size >= start) {
            file.fd = fd;
            file.start = start;
            file.key_length = key_length;
            memcpy(file.etag, header + 8, ETAG_BYTES);
            return file;
        }
        file.fd = BLOB_CORRUPT;
    }
    close(fd);
    return file;
}

int64_t keel_blob_fs_open(const char *root) {
    return open_directory(AT_FDCWD, root);
}

void keel_blob_fs_close(int64_t fd) { close((int)fd); }

int64_t keel_blob_fs_dup_root(int64_t root) { return open_directory((int)root, "."); }

static int64_t payload_fd(blob_file file) {
    if (file.fd < 0) return file.fd;
    if (lseek((int)file.fd, (off_t)file.start, SEEK_SET) >= 0) return file.fd;
    int status = map_error(errno);
    close((int)file.fd);
    return status;
}

int64_t keel_blob_fs_dir_file(int64_t parent) {
    return payload_fd(open_object((int)parent, object_name, true));
}

int64_t keel_blob_fs_file_start(int64_t fd) {
    off_t start = lseek((int)fd, 0, SEEK_CUR);
    return start < 0 ? map_error(errno) : (int64_t)start;
}

int64_t keel_blob_fs_file_end(int64_t fd) {
    struct stat st;
    return fstat((int)fd, &st) == 0 ? (int64_t)st.st_size : map_error(errno);
}

static blob_file open_record(int root, const char *name, const char *key) {
    blob_file file = open_object(root, name, false);
    if (file.fd < 0) return file;
    uint8_t stored[MAX_KEY_BYTES];
    int64_t count = read_at((int)file.fd, HEADER_BYTES, stored, (int64_t)file.key_length);
    if (count != (int64_t)file.key_length ||
        strlen(key) != file.key_length || memcmp(stored, key, file.key_length) != 0) {
        close((int)file.fd);
        file.fd = count < 0 ? count : BLOB_CORRUPT;
    }
    return file;
}

int64_t keel_blob_fs_file(int64_t root, const char *key, const char *name) {
    blob_file file = open_record((int)root, name, key);
    if (file.fd != BLOB_NOT_FOUND) return payload_fd(file);
    int parent = open_legacy_key((int)root, key);
    if (parent < 0) return parent;
    int64_t fd = keel_blob_fs_dir_file(parent);
    close(parent);
    return fd;
}

int64_t keel_blob_fs_read(int64_t fd, int64_t offset, uint8_t *out, int64_t count) {
    return read_at((int)fd, offset, out, count);
}

// The caller copies at most one chunk into its slice before it may suspend.
int64_t keel_blob_fs_read_chunk(int64_t fd, int64_t offset, int64_t count) {
    if (count < 0 || count > CHUNK_BYTES) return BLOB_CORRUPT;
    return read_at((int)fd, offset, read_chunk, count);
}

int64_t keel_blob_fs_chunk_address(void) { return (int64_t)(intptr_t)read_chunk; }

static void dispose_stage(blob_stage *stage) {
    if (stage->name[0] != '\0') unlinkat(stage->root, stage->name, 0);
    if (stage->fd >= 0) close(stage->fd);
    close(stage->root);
    free(stage->key);
    free(stage->destination);
    free(stage);
}

int64_t keel_blob_fs_stage(int64_t root, const char *key, const char *destination,
                           const uint8_t *type, int64_t length) {
    if (length < 0 || length > MAX_TYPE_BYTES) return BLOB_CORRUPT;
    size_t key_length = strlen(key);
    if (key_length == 0 || key_length > MAX_KEY_BYTES) return BLOB_DENIED;
    int anchor = open_directory((int)root, ".");
    if (anchor < 0) return anchor;
    blob_stage *stage = calloc(1, sizeof(*stage));
    if (!stage) {
        close(anchor);
        return BLOB_CORRUPT;
    }
    stage->root = anchor;
    stage->fd = -1;
    stage->key = strdup(key);
    stage->destination = strdup(destination);
    int status = stage->key && stage->destination ? make_etag(stage->etag) : BLOB_CORRUPT;
    if (status == 0) {
        snprintf(stage->name, sizeof(stage->name), ".keel-blob-stage-%.*s", ETAG_BYTES, stage->etag);
        stage->fd = openat(anchor, stage->name, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC | O_NOFOLLOW, 0600);
        if (stage->fd < 0) {
            status = map_error(errno);
            stage->name[0] = '\0';
        }
    }
    if (status == 0) {
        uint8_t header[HEADER_BYTES] = {0};
        memcpy(header, magic, sizeof(magic));
        header[4] = (uint8_t)length;
        header[5] = (uint8_t)(length >> 8);
        header[6] = (uint8_t)key_length;
        header[7] = (uint8_t)(key_length >> 8);
        memcpy(header + 8, stage->etag, ETAG_BYTES);
        status = write_all(stage->fd, header, HEADER_BYTES);
    }
    if (status == 0) status = write_all(stage->fd, (const uint8_t *)key, (int64_t)key_length);
    if (status == 0) status = write_all(stage->fd, type, length);
    if (status == 0) return (int64_t)(intptr_t)stage;
    dispose_stage(stage);
    return status;
}

int64_t keel_blob_fs_append(int64_t handle, const uint8_t *part, int64_t length) {
    blob_stage *stage = (blob_stage *)(intptr_t)handle;
    return write_all(stage->fd, part, length);
}

void keel_blob_fs_abort(int64_t handle) { dispose_stage((blob_stage *)(intptr_t)handle); }

void keel_blob_fs_stage_etag(int64_t handle, uint8_t *out) {
    blob_stage *stage = (blob_stage *)(intptr_t)handle;
    memcpy(out, stage->etag, ETAG_BYTES);
}

int64_t keel_blob_fs_try_lock(int64_t fd) {
    for (;;) {
        if (blob_canceled()) return BLOB_CANCELED;
        if (flock((int)fd, LOCK_EX | LOCK_NB) == 0) return 0;
        if (errno == EWOULDBLOCK || errno == EAGAIN) return BLOB_LOCK_BUSY;
        if (errno != EINTR) return map_error(errno);
    }
}

void keel_blob_fs_unlock(int64_t fd) { flock((int)fd, LOCK_UN); }

int64_t keel_blob_fs_stage_root(int64_t handle) {
    return ((blob_stage *)(intptr_t)handle)->root;
}

int64_t keel_blob_fs_stage_sync(int64_t handle) {
    blob_stage *stage = (blob_stage *)(intptr_t)handle;
    if (blob_canceled()) return BLOB_CANCELED;
    return fsync(stage->fd) == 0 ? 0 : map_error(errno);
}

static int compare_tag(blob_file file, bool create_only, const uint8_t *expected, int64_t length) {
    if (file.fd == BLOB_NOT_FOUND) return length >= 0 ? BLOB_PRECONDITION : 0;
    if (file.fd < 0) return (int)file.fd;
    close((int)file.fd);
    if (create_only) return BLOB_PRECONDITION;
    if (length < 0) return 0;
    return length == ETAG_BYTES && memcmp(file.etag, expected, ETAG_BYTES) == 0 ? 0 : BLOB_PRECONDITION;
}

static int compare_legacy(int parent, bool create_only, const uint8_t *expected, int64_t length) {
    if (parent == BLOB_NOT_FOUND) return length >= 0 ? BLOB_PRECONDITION : 0;
    if (parent < 0) return parent;
    struct stat st;
    if (fstatat(parent, object_name, &st, AT_SYMLINK_NOFOLLOW) != 0) {
        if (errno == ENOENT) return length >= 0 ? BLOB_PRECONDITION : 0;
        return map_error(errno);
    }
    if (!S_ISREG(st.st_mode) || st.st_nlink > 1) return BLOB_DENIED;
    if (create_only) return BLOB_PRECONDITION;
    if (length < 0) return 0;

    return compare_tag(open_object(parent, object_name, true), false, expected, length);
}

// Only legacy records have a directory tree. Prune under the root lock, and
// stop at the first directory still holding an object or a descendant.
static void prune_legacy(int root, const char *key) {
    char path[MAX_KEY_BYTES + 1];
    size_t length = strlen(key);
    if (length > MAX_KEY_BYTES) return;
    memcpy(path, key, length + 1);
    for (;;) {
        char *slash = strrchr(path, '/');
        const char *name = slash ? slash + 1 : path;
        if (slash) *slash = '\0';
        int parent = slash ? open_legacy_key(root, path) : open_directory(root, ".");
        if (parent < 0) return;
        int child = open_legacy_component(parent, name);
        int removed = child >= 0 ? unlinkat(parent, name, AT_REMOVEDIR) : -1;
        if (child >= 0) close(child);
        close(parent);
        if (removed != 0 || !slash) return;
    }
}

static int unlink_object(int parent, const char *name) {
    if (unlinkat(parent, name, 0) == 0 || errno == ENOENT) return 0;
    return map_error(errno);
}

int64_t keel_blob_fs_publish(int64_t handle, bool create_only, const uint8_t *expected, int64_t length) {
    blob_stage *stage = (blob_stage *)(intptr_t)handle;
    if (blob_canceled()) return BLOB_CANCELED;
    int root = stage->root;
    blob_file current = open_record(root, stage->destination, stage->key);
    int legacy = open_legacy_key(root, stage->key);
    int status = current.fd == BLOB_NOT_FOUND ? compare_legacy(legacy, create_only, expected, length)
                                             : compare_tag(current, create_only, expected, length);
    if (blob_canceled()) status = BLOB_CANCELED;
    if (status == 0) {
        if (renameat(root, stage->name, root, stage->destination) == 0) {
            stage->name[0] = '\0';
            if (legacy >= 0 && compare_legacy(legacy, false, NULL, -1) == 0)
                unlink_object(legacy, object_name);
        } else status = map_error(errno);
    }
    if (legacy >= 0) {
        close(legacy);
        if (status != BLOB_CANCELED) prune_legacy(root, stage->key);
    }
    return status;
}

int64_t keel_blob_fs_delete(int64_t root, const char *key, const char *name) {
    if (blob_canceled()) return BLOB_CANCELED;
    blob_file current = open_record((int)root, name, key);
    int status = compare_tag(current, false, NULL, -1);
    int legacy = status == 0 ? open_legacy_key((int)root, key) : BLOB_NOT_FOUND;
    if (status == 0 && (current.fd == BLOB_NOT_FOUND || legacy >= 0))
        status = compare_legacy(legacy, false, NULL, -1);
    if (blob_canceled()) status = BLOB_CANCELED;
    // Remove any shadowed legacy record first so it cannot reappear.
    if (status == 0 && legacy >= 0) status = unlink_object(legacy, object_name);
    if (status == 0 && current.fd >= 0) status = unlink_object((int)root, name);
    if (legacy >= 0) {
        close(legacy);
        if (status == 0) prune_legacy((int)root, key);
    }
    return status;
}

bool keel_blob_fs_has_record(int64_t root, const char *name) {
    struct stat st;
    return fstatat((int)root, name, &st, AT_SYMLINK_NOFOLLOW) == 0;
}

int64_t keel_blob_fs_record_file(int64_t root, const char *name) {
    return payload_fd(open_object((int)root, name, false));
}

int64_t keel_blob_fs_open_dir(int64_t parent, const char *name) {
    int fd = open_directory((int)parent, name);
    if (fd < 0) return fd;
    DIR *dir = fdopendir(fd);
    if (dir) return (int64_t)(intptr_t)dir;
    int result = map_error(errno);
    close(fd);
    return result;
}

int64_t keel_blob_fs_dir_fd(int64_t dir) { return dirfd((DIR *)(intptr_t)dir); }
void keel_blob_fs_close_dir(int64_t dir) { closedir((DIR *)(intptr_t)dir); }

int64_t keel_blob_fs_next_record(int64_t handle, uint8_t *out) {
    DIR *dir = (DIR *)(intptr_t)handle;
    const size_t prefix_length = sizeof(record_prefix) - 1;
    for (;;) {
        errno = 0;
        struct dirent *entry = readdir(dir);
        if (!entry) return errno == 0 ? 0 : map_error(errno);
        const char *name = entry->d_name;
        if (strncmp(name, record_prefix, prefix_length) != 0 ||
            strlen(name + prefix_length) != 64 ||
            strspn(name + prefix_length, "0123456789abcdef") != 64) continue;
        memcpy(out, name, prefix_length + 64);
        return (int64_t)(prefix_length + 64);
    }
}

int64_t keel_blob_fs_next_dir(int64_t handle, uint8_t *name) {
    DIR *dir = (DIR *)(intptr_t)handle;
    for (;;) {
        errno = 0;
        struct dirent *entry = readdir(dir);
        if (!entry) return errno == 0 ? 0 : map_error(errno);
        const char *text = entry->d_name;
        if (strcmp(text, ".") == 0 || strcmp(text, "..") == 0 ||
            strncmp(text, ".keel-blob-", 11) == 0) continue;
        struct stat st;
        if (fstatat(dirfd(dir), text, &st, AT_SYMLINK_NOFOLLOW) != 0) {
            if (errno == ENOENT) continue;
            return map_error(errno);
        }
        if (!S_ISDIR(st.st_mode)) continue;
        size_t length = strlen(text);
        if (length > 255) continue;
        memcpy(name, text, length);
        return (int64_t)length;
    }
}
