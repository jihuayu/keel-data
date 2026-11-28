#include "../x/sqlite/native/rt_sqlite_dyn.h"

#include <array>
#include <chrono>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <future>
#include <iostream>
#include <iterator>
#include <limits>
#include <string>
#include <string_view>
#include <thread>

extern "C" {
int64_t kovar_bytes_create_owned(int64_t capacity);
void kovar_bytes_destroy(int64_t handle);
int64_t kovar_bytes_len(int64_t handle);
char* kovar_bytes_data(int64_t handle);
void kovar_bytes_commit(int64_t handle, int64_t length);
int32_t kovar_bytes_is_arena_backed(int64_t handle);
int32_t kovar_bytes_push(int64_t handle, int64_t byte);
int64_t kovar_rt_audit_live_bytes(void);
int64_t kovar_rt_audit_live_handles(void);
void kovar_rt_audit_oom_arm(int64_t fail_after_allocs);
void kovar_rt_audit_oom_disarm(void);
int64_t kovar_rt_audit_oom_hits(void);
}

namespace {

namespace fs = std::filesystem;

constexpr int32_t read_write = KOVAR_SQLITE_OPEN_READWRITE | KOVAR_SQLITE_OPEN_CREATE;
constexpr int32_t unique_constraint = KOVAR_SQLITE_CONSTRAINT | (8 << 8);

void check(bool condition, const char* expression, int line) {
    if (condition) return;
    std::cerr << "line " << line << ": " << expression << " failed\n";
    std::abort();
}

#define CHECK(...) check((__VA_ARGS__), #__VA_ARGS__, __LINE__)

struct Audit {
    int64_t bytes = kovar_rt_audit_live_bytes();
    int64_t handles = kovar_rt_audit_live_handles();

    void unchanged() const {
        CHECK(kovar_rt_audit_live_bytes() == bytes);
        CHECK(kovar_rt_audit_live_handles() == handles);
    }
};

struct TempDir {
    fs::path path = fs::temp_directory_path() /
        ("kovar-rt-sqlite-" + std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()));

    TempDir() { CHECK(fs::create_directory(path)); }
    ~TempDir() {
        std::error_code error;
        fs::remove_all(path, error);
        CHECK(!error);
    }
};

int64_t open(const char* path = ":memory:", int32_t flags = read_write) {
    const int64_t db = kovar_sqlite_open(path, flags);
    if (!db) std::cerr << kovar_sqlite_errmsg(0) << '\n';
    CHECK(db != 0);
    return db;
}

int64_t prepare(int64_t db, const char* sql) {
    const int64_t stmt = kovar_sqlite_prepare(db, sql);
    if (!stmt) std::cerr << kovar_sqlite_errmsg(db) << '\n';
    CHECK(stmt != 0);
    return stmt;
}

void exec(int64_t db, const char* sql) {
    const int64_t stmt = prepare(db, sql);
    const int32_t status = kovar_sqlite_step(stmt);
    if (status != KOVAR_SQLITE_DONE) std::cerr << kovar_sqlite_errmsg(db) << '\n';
    CHECK(status == KOVAR_SQLITE_DONE);
    CHECK(kovar_sqlite_finalize(stmt) == KOVAR_SQLITE_OK);
}

int64_t scalar_int(int64_t db, const char* sql) {
    const int64_t stmt = prepare(db, sql);
    CHECK(kovar_sqlite_step(stmt) == KOVAR_SQLITE_ROW);
    CHECK(kovar_sqlite_column_type(stmt, 0) == KOVAR_SQLITE_INTEGER);
    const int64_t result = kovar_sqlite_column_int64(stmt, 0);
    CHECK(kovar_sqlite_step(stmt) == KOVAR_SQLITE_DONE);
    CHECK(kovar_sqlite_finalize(stmt) == KOVAR_SQLITE_OK);
    return result;
}

std::string scalar_text(int64_t db, const char* sql) {
    const int64_t stmt = prepare(db, sql);
    CHECK(kovar_sqlite_step(stmt) == KOVAR_SQLITE_ROW);
    CHECK(kovar_sqlite_column_type(stmt, 0) == KOVAR_SQLITE_TEXT);
    const int64_t buffer = kovar_bytes_create_owned(0);
    CHECK(buffer && kovar_sqlite_column_text_into(stmt, 0, buffer) == 0);
    CHECK(buffer != 0);
    CHECK(kovar_sqlite_step(stmt) == KOVAR_SQLITE_DONE);
    CHECK(kovar_sqlite_finalize(stmt) == KOVAR_SQLITE_OK);
    const std::string result(kovar_sqlite_text_view(buffer));
    kovar_bytes_destroy(buffer);
    return result;
}

void test_typed_memory() {
    const Audit initial;
    const int64_t db = open();
    CHECK(kovar_rt_audit_live_handles() == initial.handles + 1);
    CHECK(kovar_rt_audit_live_bytes() > initial.bytes);
    exec(db, "CREATE TABLE valueset (missing, low, high, real, utf8, binary, empty, empty_text)");

    const int64_t insert = prepare(db, "INSERT INTO valueset VALUES (?, ?, ?, ?, ?, ?, ?, ?)");
    CHECK(kovar_rt_audit_live_handles() == initial.handles + 2);
    CHECK(kovar_sqlite_bind_parameter_count(insert) == 8);
    constexpr auto low = std::numeric_limits<int64_t>::min();
    constexpr auto high = std::numeric_limits<int64_t>::max();
    std::string text = "Kovar \xe7\x8c\xab";
    const std::array<uint8_t, 5> raw{0, 0xff, 1, 0, 0x7f};
    const int64_t binary = kovar_bytes_create_owned(raw.size());
    const int64_t empty = kovar_bytes_create_owned(0);
    CHECK(binary != 0 && empty != 0);
    std::memcpy(kovar_bytes_data(binary), raw.data(), raw.size());
    kovar_bytes_commit(binary, raw.size());

    CHECK(kovar_sqlite_bind_null(insert, 1) == KOVAR_SQLITE_OK);
    CHECK(kovar_sqlite_bind_int64(insert, 2, low) == KOVAR_SQLITE_OK);
    CHECK(kovar_sqlite_bind_int64(insert, 3, high) == KOVAR_SQLITE_OK);
    CHECK(kovar_sqlite_bind_double(insert, 4, -3.125) == KOVAR_SQLITE_OK);
    CHECK(kovar_sqlite_bind_text(insert, 5, text.c_str()) == KOVAR_SQLITE_OK);
    CHECK(kovar_sqlite_bind_blob(insert, 6, binary) == KOVAR_SQLITE_OK);
    CHECK(kovar_sqlite_bind_blob(insert, 7, empty) == KOVAR_SQLITE_OK);
    CHECK(kovar_sqlite_bind_text(insert, 8, "") == KOVAR_SQLITE_OK);
    text[0] = 'X';
    std::memset(kovar_bytes_data(binary), 0, raw.size());
    kovar_bytes_destroy(binary);
    kovar_bytes_destroy(empty);
    CHECK(kovar_sqlite_step(insert) == KOVAR_SQLITE_DONE);
    CHECK(kovar_sqlite_changes(db) == 1 && kovar_sqlite_total_changes(db) == 1);
    CHECK(kovar_sqlite_last_insert_rowid(db) == 1);
    CHECK(kovar_sqlite_reset(insert) == KOVAR_SQLITE_OK);
    CHECK(kovar_sqlite_clear_bindings(insert) == KOVAR_SQLITE_OK);
    CHECK(kovar_sqlite_step(insert) == KOVAR_SQLITE_DONE);
    CHECK(kovar_sqlite_finalize(insert) == KOVAR_SQLITE_OK);

    const int64_t select = prepare(db, "SELECT * FROM valueset ORDER BY rowid; -- trailing comment");
    CHECK(kovar_sqlite_column_count(select) == 8);
    CHECK(kovar_sqlite_step(select) == KOVAR_SQLITE_ROW);
    const int64_t name = kovar_bytes_create_owned(0);
    CHECK(name && kovar_sqlite_column_name_into(select, 5, name) == 0);
    CHECK(name != 0 && std::string_view(kovar_sqlite_text_view(name)) == "binary");
    CHECK(kovar_sqlite_column_type(select, 0) == KOVAR_SQLITE_NULL);
    CHECK(kovar_sqlite_column_type(select, 1) == KOVAR_SQLITE_INTEGER);
    CHECK(kovar_sqlite_column_int64(select, 1) == low);
    CHECK(kovar_sqlite_column_int64(select, 2) == high);
    CHECK(kovar_sqlite_column_type(select, 3) == KOVAR_SQLITE_FLOAT);
    CHECK(kovar_sqlite_column_double(select, 3) == -3.125);
    const int64_t stored_text = kovar_bytes_create_owned(0);
    CHECK(stored_text && kovar_sqlite_column_text_into(select, 4, stored_text) == 0);
    CHECK(stored_text != 0);
    CHECK(kovar_sqlite_column_type(select, 5) == KOVAR_SQLITE_BLOB);
    const int64_t stored_blob = kovar_bytes_create_owned(0);
    CHECK(stored_blob && kovar_sqlite_column_blob_into(select, 5, stored_blob) == 0);
    CHECK(stored_blob != 0);
    CHECK(kovar_sqlite_column_type(select, 6) == KOVAR_SQLITE_BLOB);
    const int64_t stored_empty = kovar_bytes_create_owned(0);
    CHECK(stored_empty && kovar_sqlite_column_blob_into(select, 6, stored_empty) == 0);
    CHECK(stored_empty != 0 && kovar_bytes_len(stored_empty) == 0);
    CHECK(kovar_sqlite_column_type(select, 7) == KOVAR_SQLITE_TEXT);
    const int64_t stored_empty_text = kovar_bytes_create_owned(0);
    CHECK(stored_empty_text && kovar_sqlite_column_text_into(select, 7, stored_empty_text) == 0);
    CHECK(stored_empty_text != 0 && std::string_view(kovar_sqlite_text_view(stored_empty_text)).empty());
    CHECK(kovar_sqlite_step(select) == KOVAR_SQLITE_ROW);
    for (int64_t i = 0; i < 8; ++i) CHECK(kovar_sqlite_column_type(select, i) == KOVAR_SQLITE_NULL);
    CHECK(kovar_sqlite_step(select) == KOVAR_SQLITE_DONE);

    // Close owns the outstanding SELECT; the copied cells remain valid.
    CHECK(kovar_sqlite_close(db) == KOVAR_SQLITE_OK);
    CHECK(std::string_view(kovar_sqlite_text_view(stored_text)) == "Kovar \xe7\x8c\xab");
    CHECK(kovar_bytes_len(stored_blob) == static_cast<int64_t>(raw.size()));
    CHECK(std::memcmp(kovar_bytes_data(stored_blob), raw.data(), raw.size()) == 0);
    CHECK(kovar_bytes_is_arena_backed(stored_blob) == 0);
    for (auto buffer : {name, stored_text, stored_blob, stored_empty, stored_empty_text}) {
        kovar_bytes_destroy(buffer);
    }
    initial.unchanged();
}

void test_sql_errors_and_scripts() {
    const Audit initial;
    const int64_t db = open("file::memory:?cache=private", read_write | KOVAR_SQLITE_OPEN_URI);
    CHECK(kovar_sqlite_prepare(db, "CREATE TABLE t(x); SELECT 1") == 0);
    CHECK(kovar_sqlite_errcode(db) == KOVAR_SQLITE_ERROR);
    CHECK(scalar_int(db, "SELECT count(*) FROM sqlite_master") == 0);
    CHECK(kovar_sqlite_prepare(db, "SELECT FROM") == 0);
    CHECK(kovar_sqlite_errcode(db) == KOVAR_SQLITE_ERROR);
    CHECK(std::string_view(kovar_sqlite_errmsg(db)).find("syntax error") != std::string_view::npos);

    const char* script = "; CREATE TABLE t(x UNIQUE); INSERT INTO t VALUES (1); -- done";
    int64_t offset = 0;
    for (int i = 0; i < 2; ++i) {
        const int64_t stmt = kovar_sqlite_prepare_next(db, script, offset);
        CHECK(stmt != 0 && kovar_sqlite_next_offset(stmt) > offset);
        offset = kovar_sqlite_next_offset(stmt);
        CHECK(kovar_sqlite_step(stmt) == KOVAR_SQLITE_DONE);
        CHECK(kovar_sqlite_finalize(stmt) == KOVAR_SQLITE_OK);
    }
    CHECK(kovar_sqlite_prepare_next(db, script, offset) == 0);
    CHECK(kovar_sqlite_errcode(db) == KOVAR_SQLITE_OK);

    CHECK(kovar_sqlite_get_autocommit(db) == 1);
    exec(db, "BEGIN");
    CHECK(kovar_sqlite_get_autocommit(db) == 0);
    exec(db, "SAVEPOINT hold");
    exec(db, "INSERT INTO t VALUES (2)");
    exec(db, "ROLLBACK TO hold");
    exec(db, "RELEASE hold");
    const int64_t insert = prepare(db, "INSERT INTO t VALUES (?)");
    CHECK(kovar_sqlite_bind_int64(insert, 1, 1) == KOVAR_SQLITE_OK);
    CHECK(kovar_sqlite_step(insert) == unique_constraint);
    CHECK(kovar_sqlite_errcode(db) == KOVAR_SQLITE_CONSTRAINT);
    CHECK(kovar_sqlite_extended_errcode(db) == unique_constraint);
    CHECK(std::string_view(kovar_sqlite_errmsg(db)).find("t.x") != std::string_view::npos);
    CHECK(kovar_sqlite_reset(insert) == unique_constraint);
    CHECK(kovar_sqlite_bind_int64(insert, 1, 3) == KOVAR_SQLITE_OK);
    CHECK(kovar_sqlite_step(insert) == KOVAR_SQLITE_DONE);
    CHECK(kovar_sqlite_finalize(insert) == KOVAR_SQLITE_OK);
    exec(db, "COMMIT");
    CHECK(kovar_sqlite_get_autocommit(db) == 1);
    CHECK(scalar_int(db, "SELECT sum(x) FROM t") == 4);
    CHECK(kovar_sqlite_close(db) == KOVAR_SQLITE_OK);
    initial.unchanged();
}

void test_single_statement_preflight() {
    const Audit initial;
    const int64_t db = open();
    exec(db, "PRAGMA foreign_keys=OFF");
    CHECK(kovar_sqlite_prepare(db, "PRAGMA foreign_keys=ON; SELECT 1") == 0);
    CHECK(kovar_sqlite_errcode(db) == KOVAR_SQLITE_ERROR);
    CHECK(scalar_int(db, "PRAGMA foreign_keys") == 0);

    kovar_rt_audit_oom_arm(0);
    CHECK(kovar_sqlite_prepare(db, "\xef\xbb\xbf ;/* lead ; */ pRaGmA foreign_keys=ON; -- tail\nSELECT 1") == 0);
    CHECK(kovar_sqlite_errcode(db) == KOVAR_SQLITE_ERROR && kovar_rt_audit_oom_hits() == 0);
    kovar_rt_audit_oom_disarm();
    CHECK(scalar_int(db, "PRAGMA foreign_keys") == 0);

    CHECK(scalar_text(db, "SELECT 'it''s; quoted' AS \"a\"\";b\"; /* tail ; */") == "it's; quoted");
    CHECK(scalar_int(db, "SELECT 7 AS `a``;b`; ; -- tail") == 7);
    CHECK(scalar_int(db, "SELECT 8 AS [a;b]") == 8);
    CHECK(scalar_int(db, "SELECT 1;\v") == 1);
    const int64_t param = prepare(db, "SELECT $slot(a;b);");
    CHECK(kovar_sqlite_bind_int64(param, 1, 9) == KOVAR_SQLITE_OK);
    CHECK(kovar_sqlite_step(param) == KOVAR_SQLITE_ROW && kovar_sqlite_column_int64(param, 0) == 9);
    CHECK(kovar_sqlite_finalize(param) == KOVAR_SQLITE_OK);

    exec(db, "CREATE TABLE source (x)");
    exec(db, "CREATE TABLE log (x)");
    exec(db, "CREATE TEMPORARY TRIGGER log_it AFTER INSERT ON source BEGIN "
             "INSERT INTO log VALUES (CASE WHEN new.x = 1 THEN 10 ELSE 0 END); "
             "INSERT INTO log VALUES (20); /* end of body */ END; -- tail");
    exec(db, "INSERT INTO source VALUES (1)");
    CHECK(scalar_int(db, "SELECT sum(x) FROM log") == 30);
    kovar_rt_audit_oom_arm(0);
    CHECK(kovar_sqlite_prepare(db, "CREATE TEMP TRIGGER extra AFTER INSERT ON source BEGIN "
                                  "INSERT INTO log VALUES (1); END; SELECT 1") == 0);
    CHECK(kovar_sqlite_errcode(db) == KOVAR_SQLITE_ERROR && kovar_rt_audit_oom_hits() == 0);
    kovar_rt_audit_oom_disarm();
    CHECK(kovar_sqlite_close(db) == KOVAR_SQLITE_OK);
    initial.unchanged();
}

void test_handle_reuse() {
    const Audit initial;
    kovar_rt_audit_oom_arm(1);
    CHECK(kovar_sqlite_open(":memory:", read_write) == 0);
    CHECK(kovar_sqlite_errcode(0) == KOVAR_SQLITE_NOMEM && kovar_rt_audit_oom_hits() == 1);
    initial.unchanged();

    const int64_t db = open();
    std::array<int64_t, 7> statements;
    for (auto& stmt : statements) stmt = prepare(db, "SELECT 1");
    const Audit full;
    kovar_rt_audit_oom_arm(1);
    CHECK(kovar_sqlite_prepare(db, "SELECT 2") == 0);
    CHECK(kovar_sqlite_errcode(db) == KOVAR_SQLITE_NOMEM && kovar_rt_audit_oom_hits() == 1);
    full.unchanged();
    const int64_t extra = prepare(db, "SELECT 2");
    CHECK(kovar_sqlite_finalize(extra) == KOVAR_SQLITE_OK);
    const int64_t reused = prepare(db, "SELECT 3");
    CHECK(reused != extra && kovar_sqlite_step(extra) == KOVAR_SQLITE_CLOSED);
    CHECK(kovar_sqlite_finalize(extra) == KOVAR_SQLITE_OK);
    CHECK(kovar_sqlite_step(reused) == KOVAR_SQLITE_ROW);
    CHECK(kovar_sqlite_column_int64(reused, 0) == 3);

    CHECK(kovar_sqlite_close(db) == KOVAR_SQLITE_OK);
    initial.unchanged();
    const int64_t fresh = open();
    CHECK(fresh != db && kovar_sqlite_is_open(db) == 0 && kovar_sqlite_is_open(fresh) == 1);
    CHECK(kovar_sqlite_busy_timeout(db, 0) == KOVAR_SQLITE_CLOSED);
    CHECK(kovar_sqlite_close(db) == KOVAR_SQLITE_OK);
    for (const auto stmt : statements) {
        CHECK(kovar_sqlite_stmt_is_open(stmt) == 0);
        CHECK(kovar_sqlite_step(stmt) == KOVAR_SQLITE_CLOSED);
    }
    CHECK(kovar_sqlite_close(fresh) == KOVAR_SQLITE_OK);
    initial.unchanged();
}

void test_wal_and_busy(const std::string& path) {
    const Audit initial;
    CHECK(kovar_sqlite_open(path.c_str(), KOVAR_SQLITE_OPEN_READWRITE) == 0);
    CHECK(kovar_sqlite_errcode(0) == KOVAR_SQLITE_CANTOPEN);
    CHECK(std::string_view(kovar_sqlite_errmsg(0)).find("open") != std::string_view::npos);
    initial.unchanged();
    const int64_t writer = open(path.c_str());
    CHECK(scalar_text(writer, "PRAGMA journal_mode=WAL") == "wal");
    exec(writer, "CREATE TABLE data (x)");
    exec(writer, "INSERT INTO data VALUES (1)");
    const int64_t reader = open(path.c_str(), KOVAR_SQLITE_OPEN_READWRITE);
    CHECK(kovar_sqlite_busy_timeout(reader, 1) == KOVAR_SQLITE_OK);

    exec(writer, "BEGIN IMMEDIATE");
    exec(writer, "INSERT INTO data VALUES (2)");
    CHECK(scalar_int(reader, "SELECT count(*) FROM data") == 1);
    const int64_t begin = prepare(reader, "BEGIN IMMEDIATE");
    CHECK(kovar_sqlite_step(begin) == KOVAR_SQLITE_BUSY);
    CHECK(kovar_sqlite_errcode(reader) == KOVAR_SQLITE_BUSY);
    CHECK(kovar_sqlite_reset(begin) == KOVAR_SQLITE_BUSY);
    exec(writer, "COMMIT");
    CHECK(kovar_sqlite_step(begin) == KOVAR_SQLITE_DONE);
    CHECK(kovar_sqlite_finalize(begin) == KOVAR_SQLITE_OK);
    exec(reader, "ROLLBACK");
    CHECK(scalar_int(reader, "SELECT sum(x) FROM data") == 3);

    // A blocked step on one connection must not hold the handle registry
    // or prevent a different connection from releasing the writer lock.
    CHECK(kovar_sqlite_busy_timeout(reader, 2000) == KOVAR_SQLITE_OK);
    exec(writer, "BEGIN IMMEDIATE");
    const int64_t waiting = prepare(reader, "BEGIN IMMEDIATE");
    std::promise<void> starting;
    auto started = starting.get_future();
    auto step = std::async(std::launch::async, [&] {
        starting.set_value();
        return kovar_sqlite_step(waiting);
    });
    started.wait();
    CHECK(step.wait_for(std::chrono::milliseconds(25)) == std::future_status::timeout);
    exec(writer, "COMMIT");
    CHECK(step.get() == KOVAR_SQLITE_DONE);
    CHECK(kovar_sqlite_finalize(waiting) == KOVAR_SQLITE_OK);
    exec(reader, "ROLLBACK");
    CHECK(kovar_sqlite_close(reader) == KOVAR_SQLITE_OK);
    CHECK(kovar_sqlite_close(writer) == KOVAR_SQLITE_OK);

    const int64_t readonly = open(path.c_str(), KOVAR_SQLITE_OPEN_READONLY);
    CHECK(scalar_int(readonly, "SELECT count(*) FROM data") == 2);
    CHECK(kovar_sqlite_close(readonly) == KOVAR_SQLITE_OK);
    initial.unchanged();
}

void test_oom_rollback(const std::string& path) {
    const Audit initial;
    kovar_rt_audit_oom_arm(0);
    CHECK(kovar_sqlite_open(":memory:", read_write) == 0);
    CHECK(kovar_sqlite_errcode(0) == KOVAR_SQLITE_NOMEM && kovar_rt_audit_oom_hits() == 1);
    initial.unchanged();

    const int64_t db = open(path.c_str());
    exec(db, "BEGIN IMMEDIATE");
    exec(db, "INSERT INTO data VALUES (99)");
    const Audit active;
    kovar_rt_audit_oom_arm(0);
    CHECK(kovar_sqlite_prepare(db, "SELECT 1") == 0);
    CHECK(kovar_sqlite_errcode(db) == KOVAR_SQLITE_NOMEM && kovar_rt_audit_oom_hits() == 1);
    active.unchanged();

    const int64_t stmt = prepare(db, "SELECT x'010002' UNION ALL SELECT ?");
    const Audit prepared;
    kovar_rt_audit_oom_arm(0);
    CHECK(kovar_sqlite_bind_text(stmt, 1, "hello") == KOVAR_SQLITE_NOMEM);
    CHECK(kovar_rt_audit_oom_hits() == 1);
    prepared.unchanged();
    CHECK(kovar_sqlite_bind_text(stmt, 1, "hello") == KOVAR_SQLITE_OK);
    CHECK(kovar_sqlite_step(stmt) == KOVAR_SQLITE_ROW);
    const int64_t buffer = kovar_bytes_create_owned(0);
    CHECK(buffer != 0);
    kovar_rt_audit_oom_arm(0);
    CHECK(kovar_sqlite_column_blob_into(stmt, 0, buffer) == -1);
    CHECK(kovar_sqlite_errcode(db) == KOVAR_SQLITE_NOMEM && kovar_rt_audit_oom_hits() == 1);
    CHECK(kovar_bytes_len(buffer) == 0);
    kovar_bytes_destroy(buffer);
    prepared.unchanged();
    kovar_rt_audit_oom_arm(0);
    CHECK(kovar_sqlite_step(stmt) == KOVAR_SQLITE_NOMEM && kovar_rt_audit_oom_hits() == 1);
    CHECK(kovar_sqlite_close(db) == KOVAR_SQLITE_OK);
    kovar_rt_audit_oom_disarm();
    initial.unchanged();

    const int64_t reopened = open(path.c_str());
    CHECK(scalar_int(reopened, "SELECT sum(x) FROM data") == 3);
    CHECK(kovar_sqlite_close(reopened) == KOVAR_SQLITE_OK);
    initial.unchanged();
}

void test_returning_rollback(const std::string& path) {
    const Audit initial;
    const int64_t db = open(path.c_str());
    exec(db, "CREATE TABLE returned_values (x)");
    const int64_t unrelated = prepare(db, "COMMIT");
    const int64_t insert = prepare(db, "INSERT INTO returned_values VALUES (99) RETURNING x");
    CHECK(kovar_sqlite_get_autocommit(db) == 1);
    CHECK(kovar_sqlite_begin_rows(insert) == KOVAR_SQLITE_OK);
    CHECK(kovar_sqlite_get_autocommit(db) == 0);
    CHECK(kovar_sqlite_step(insert) == KOVAR_SQLITE_ROW);
    CHECK(kovar_sqlite_column_int64(insert, 0) == 99);
    CHECK(kovar_sqlite_step(unrelated) == KOVAR_SQLITE_BUSY);

    const int64_t name = kovar_bytes_create_owned(0);
    CHECK(name != 0);
    kovar_rt_audit_oom_arm(0);
    CHECK(kovar_sqlite_column_name_into(insert, 0, name) == -1);
    CHECK(kovar_sqlite_errcode(db) == KOVAR_SQLITE_NOMEM && kovar_rt_audit_oom_hits() == 1);
    kovar_bytes_destroy(name);
    CHECK(kovar_sqlite_close(db) == KOVAR_SQLITE_OK);
    initial.unchanged();

    const int64_t reopened = open(path.c_str());
    CHECK(scalar_int(reopened, "SELECT count(*) FROM returned_values") == 0);
    const int64_t retry = prepare(reopened, "INSERT INTO returned_values VALUES (99) RETURNING x");
    CHECK(kovar_sqlite_begin_rows(retry) == KOVAR_SQLITE_OK);
    CHECK(kovar_sqlite_step(retry) == KOVAR_SQLITE_ROW);
    CHECK(kovar_sqlite_step(retry) == KOVAR_SQLITE_DONE);
    kovar_rt_audit_oom_arm(0);
    CHECK(kovar_sqlite_finish_rows(retry) == KOVAR_SQLITE_NOMEM && kovar_rt_audit_oom_hits() == 1);
    CHECK(kovar_sqlite_abort_rows(retry) == KOVAR_SQLITE_OK);
    CHECK(kovar_sqlite_get_autocommit(reopened) == 1);
    CHECK(scalar_int(reopened, "SELECT count(*) FROM returned_values") == 0);
    CHECK(kovar_sqlite_finalize(retry) == KOVAR_SQLITE_OK);
    CHECK(kovar_sqlite_close(reopened) == KOVAR_SQLITE_OK);
    initial.unchanged();
}

void test_named_parameters_and_interrupt() {
    const Audit initial;
    const int64_t db = open();
    const int64_t params = prepare(db, "SELECT :value + @value + $value + :value");
    CHECK(kovar_sqlite_bind_parameter_count(params) == 3);
    CHECK(kovar_sqlite_bind_parameter_index(params, "value") == 0);
    CHECK(kovar_sqlite_bind_parameter_index(params, ":missing") == 0);
    for (const char* name : {":value", "@value", "$value"}) {
        const int index = kovar_sqlite_bind_parameter_index(params, name);
        CHECK(index >= 1 && index <= 3);
        CHECK(kovar_sqlite_bind_int64(params, index, index) == KOVAR_SQLITE_OK);
    }
    CHECK(kovar_sqlite_interrupt(db) == KOVAR_SQLITE_OK); // Idle interrupts are no-ops.
    CHECK(kovar_sqlite_step(params) == KOVAR_SQLITE_ROW);
    CHECK(kovar_sqlite_column_int64(params, 0) == 7);
    CHECK(kovar_sqlite_finalize(params) == KOVAR_SQLITE_OK);
    CHECK(kovar_sqlite_bind_parameter_index(params, ":value") == KOVAR_SQLITE_CLOSED);
    CHECK(kovar_sqlite_interrupt(params) == KOVAR_SQLITE_CLOSED);

    // Yield one row before starting the long computation, so cancellation
    // also works if the stepping thread has yet to reenter SQLite.
    const int64_t query = prepare(db, "WITH RECURSIVE n(x) AS (VALUES(1) UNION ALL "
        "SELECT x+1 FROM n WHERE x<50000000) SELECT 0 UNION ALL SELECT sum(x) FROM n");
    CHECK(kovar_sqlite_step(query) == KOVAR_SQLITE_ROW);
    std::promise<void> starting;
    auto started = starting.get_future();
    auto step = std::async(std::launch::async, [&] {
        starting.set_value();
        return kovar_sqlite_step(query);
    });
    started.wait();
    CHECK(step.wait_for(std::chrono::milliseconds(20)) == std::future_status::timeout);
    CHECK(kovar_sqlite_interrupt(db) == KOVAR_SQLITE_OK);
    CHECK(step.wait_for(std::chrono::seconds(2)) == std::future_status::ready);
    CHECK(step.get() == KOVAR_SQLITE_INTERRUPT);
    CHECK(kovar_sqlite_errcode(db) == KOVAR_SQLITE_INTERRUPT);
    CHECK(kovar_sqlite_finalize(query) == KOVAR_SQLITE_INTERRUPT);
    CHECK(scalar_int(db, "SELECT 42") == 42);

    auto interrupt = std::async(std::launch::async, [&] {
        while (kovar_sqlite_interrupt(db) == KOVAR_SQLITE_OK) std::this_thread::yield();
    });
    CHECK(kovar_sqlite_close(db) == KOVAR_SQLITE_OK);
    interrupt.get();
    CHECK(kovar_sqlite_interrupt(db) == KOVAR_SQLITE_CLOSED);
    initial.unchanged();
}

void test_checkpoint_and_backup(const fs::path& directory) {
    const Audit initial;
    const auto source_path = (directory / "source.db").string();
    const auto dest_path = (directory / "backup.db").string();
    const int64_t source = open(source_path.c_str());
    kovar_sqlite_checkpoint_frames_t frames{};
    exec(source, "PRAGMA page_size=4096");
    CHECK(scalar_text(source, "PRAGMA journal_mode=WAL") == "wal");
    exec(source, "CREATE TABLE data (x)");
    const auto insert = prepare(source, "INSERT INTO data VALUES (zeroblob(1048576)) RETURNING rowid");
    CHECK(kovar_sqlite_step_rows(insert) == KOVAR_SQLITE_ROW);
    const int busy = kovar_sqlite_backup_to(source, dest_path.c_str()) & 255;
    CHECK(busy == KOVAR_SQLITE_BUSY || busy == KOVAR_SQLITE_LOCKED);
    CHECK(!fs::exists(dest_path));
    CHECK(kovar_sqlite_reset_session(source) == KOVAR_SQLITE_OK);
    CHECK(kovar_sqlite_column_type(insert, 0) == 0);
    CHECK(kovar_sqlite_finalize(insert) == KOVAR_SQLITE_OK);
    CHECK(scalar_int(source, "SELECT count(*) FROM data") == 0);
    exec(source, "INSERT INTO data VALUES (zeroblob(1048576))");
    CHECK(kovar_sqlite_wal_checkpoint(source, -1, &frames) == KOVAR_SQLITE_MISUSE);
    CHECK(frames.log_frames == -1 && frames.checkpointed_frames == -1);
    CHECK(kovar_sqlite_wal_checkpoint(source, KOVAR_SQLITE_CHECKPOINT_PASSIVE, &frames) == KOVAR_SQLITE_OK);
    CHECK(frames.log_frames > 0 && frames.checkpointed_frames == frames.log_frames);

    // The source stays open and may continue writing after the backup.
    CHECK(kovar_sqlite_backup_to(source, source_path.c_str()) == KOVAR_SQLITE_MISUSE);
#if !defined(_WIN32)
    const auto alias = directory / "source-alias.db";
    fs::create_hard_link(source_path, alias);
    CHECK(kovar_sqlite_backup_to(source, alias.c_str()) == KOVAR_SQLITE_MISUSE);
    CHECK(fs::equivalent(source_path, alias));
#endif
    CHECK(kovar_sqlite_backup_to(source, dest_path.c_str()) == KOVAR_SQLITE_OK);
    exec(source, "INSERT INTO data VALUES (zeroblob(1048576))");
    const auto new_dest = (directory / "new-backup.db").string();
    kovar_rt_audit_oom_arm(2);
    CHECK(kovar_sqlite_backup_to(source, new_dest.c_str()) == KOVAR_SQLITE_NOMEM);
    CHECK(kovar_rt_audit_oom_hits() == 1);
    kovar_rt_audit_oom_disarm();
    CHECK(!fs::exists(new_dest));

    kovar_rt_audit_oom_arm(2); // Abort during the backup copy.
    CHECK(kovar_sqlite_backup_to(source, dest_path.c_str()) == KOVAR_SQLITE_NOMEM);
    CHECK(kovar_rt_audit_oom_hits() == 1);
    kovar_rt_audit_oom_disarm();
    const auto dest = open(dest_path.c_str(), KOVAR_SQLITE_OPEN_READONLY);
    CHECK(scalar_int(dest, "SELECT sum(length(x)) FROM data") == 1048576);
    CHECK(kovar_sqlite_close(dest) == KOVAR_SQLITE_OK);

    for (const auto mode : {KOVAR_SQLITE_CHECKPOINT_FULL, KOVAR_SQLITE_CHECKPOINT_RESTART,
                           KOVAR_SQLITE_CHECKPOINT_TRUNCATE}) {
        CHECK(kovar_sqlite_wal_checkpoint(source, mode, &frames) == KOVAR_SQLITE_OK);
        CHECK(frames.log_frames >= 0 && frames.checkpointed_frames == frames.log_frames);
    }
    CHECK(frames.log_frames == 0);
    CHECK(kovar_sqlite_close(source) == KOVAR_SQLITE_OK);
    CHECK(kovar_sqlite_wal_checkpoint(source, KOVAR_SQLITE_CHECKPOINT_PASSIVE, &frames) == KOVAR_SQLITE_CLOSED);
    CHECK(frames.log_frames == -1 && frames.checkpointed_frames == -1);
    CHECK(kovar_sqlite_backup_to(source, dest_path.c_str()) == KOVAR_SQLITE_CLOSED);
    initial.unchanged();
}

void test_failed_backup_preserves_destination(const fs::path& directory) {
    const Audit initial;
    const auto dest_path = (directory / "preserved-backup.db").string();
    const auto source = open();
    exec(source, "CREATE TABLE data (x)");
    exec(source, "INSERT INTO data VALUES (2)");

    const auto previous = open(dest_path.c_str());
    exec(previous, "CREATE TABLE data (x)");
    exec(previous, "INSERT INTO data VALUES (1)");
    CHECK(kovar_sqlite_close(previous) == KOVAR_SQLITE_OK);
#if !defined(_WIN32)
    const auto alias = directory / "previous-backup.db";
    fs::create_hard_link(dest_path, alias);
#endif

    exec(source, "BEGIN IMMEDIATE");
    exec(source, "INSERT INTO data VALUES (3)");
    const int busy = kovar_sqlite_backup_to(source, dest_path.c_str()) & 255;
    CHECK(busy == KOVAR_SQLITE_BUSY || busy == KOVAR_SQLITE_LOCKED);
    CHECK(fs::is_regular_file(dest_path));
#if !defined(_WIN32)
    CHECK(fs::equivalent(dest_path, alias));
#endif
    const auto preserved = open(dest_path.c_str(), KOVAR_SQLITE_OPEN_READONLY);
    CHECK(scalar_int(preserved, "SELECT x FROM data") == 1);
    CHECK(kovar_sqlite_close(preserved) == KOVAR_SQLITE_OK);

    exec(source, "ROLLBACK");
    const auto read_file = [](const std::string& path) {
        std::ifstream file(path, std::ios::binary);
        CHECK(file.is_open());
        return std::string(std::istreambuf_iterator<char>(file), std::istreambuf_iterator<char>());
    };
    const auto check_no_backup_temps = [&directory] {
        for (const auto& file : fs::directory_iterator(directory)) {
            CHECK(file.path().filename().string().find(".kovar-tmp-") == std::string::npos);
        }
    };
    const auto previous_bytes = read_file(dest_path);
    for (const char* suffix : {"-journal", "-wal", "-shm"}) {
        const auto sidecar_path = dest_path + suffix;
        {
            std::ofstream sidecar(sidecar_path, std::ios::binary);
            sidecar << "existing recovery data";
            sidecar.close();
            CHECK(sidecar.good());
        }
        CHECK(kovar_sqlite_backup_to(source, dest_path.c_str()) == KOVAR_SQLITE_BUSY);
        CHECK(std::string_view(kovar_sqlite_errmsg(source)).find("recovery sidecar") != std::string_view::npos);
#ifdef _WIN32
        if (std::string_view(suffix) == "-journal") {
            const auto trailing_dot_path = dest_path + ".";
            CHECK(kovar_sqlite_backup_to(source, trailing_dot_path.c_str()) == KOVAR_SQLITE_CANTOPEN);
            CHECK(kovar_sqlite_backup_to(source, (R"(\\.\)" + trailing_dot_path).c_str()) == KOVAR_SQLITE_CANTOPEN);
        }
#endif
        CHECK(read_file(dest_path) == previous_bytes);
        CHECK(read_file(sidecar_path) == "existing recovery data");
        check_no_backup_temps();
        CHECK(fs::remove(sidecar_path));
    }

    CHECK(kovar_sqlite_backup_to(source, dest_path.c_str()) == KOVAR_SQLITE_OK);
    CHECK(kovar_sqlite_close(source) == KOVAR_SQLITE_OK);
    const auto replacement = open(dest_path.c_str(), KOVAR_SQLITE_OPEN_READONLY);
    CHECK(scalar_int(replacement, "SELECT x FROM data") == 2);
    CHECK(kovar_sqlite_close(replacement) == KOVAR_SQLITE_OK);
#if !defined(_WIN32)
    CHECK(!fs::equivalent(dest_path, alias));
    const auto original = open(alias.c_str(), KOVAR_SQLITE_OPEN_READONLY);
    CHECK(scalar_int(original, "SELECT x FROM data") == 1);
    CHECK(kovar_sqlite_close(original) == KOVAR_SQLITE_OK);
#endif
    check_no_backup_temps();
    initial.unchanged();
}

void test_incremental_blob(const fs::path& directory) {
    const Audit initial;
    const auto path = (directory / "blob.db").string();
    const int64_t db = open(path.c_str());
    exec(db, "CREATE TABLE data(x BLOB)");
    exec(db, "INSERT INTO data VALUES (zeroblob(8))");
    CHECK(kovar_sqlite_blob_open(db, "main", "data", "x", 2, 1) == 0);
    CHECK(kovar_sqlite_errcode(db) == KOVAR_SQLITE_ERROR);
    CHECK(kovar_sqlite_blob_open(db, "temp", "data", "x", 1, 0) == 0);

    // Fill the registry to force a failure after the native BLOB opens.
    std::array<int64_t, 7> statements;
    for (auto& stmt : statements) stmt = prepare(db, "SELECT 1");
    const Audit filled;
    for (int64_t fail_after : {0, 1}) {
        kovar_rt_audit_oom_arm(fail_after);
        CHECK(kovar_sqlite_blob_open(db, "main", "data", "x", 1, 1) == 0);
        CHECK(kovar_sqlite_errcode(db) == KOVAR_SQLITE_NOMEM && kovar_rt_audit_oom_hits() == 1);
        kovar_rt_audit_oom_disarm();
        filled.unchanged();
    }
    for (auto stmt : statements) CHECK(kovar_sqlite_finalize(stmt) == KOVAR_SQLITE_OK);

    const int64_t writer = kovar_sqlite_blob_open(db, "main", "data", "x", 1, 1);
    const int64_t reader = kovar_sqlite_blob_open(db, "main", "data", "x", 1, 0);
    CHECK(writer && reader && kovar_sqlite_blob_is_open(writer));
    CHECK(kovar_rt_audit_live_handles() == initial.handles + 3);
    CHECK(!kovar_sqlite_blob_is_open(db) && !kovar_sqlite_stmt_is_open(writer));
    CHECK(kovar_sqlite_blob_bytes(writer) == 8);

    const int64_t bytes = kovar_bytes_create_owned(0);
    CHECK(bytes != 0);
    kovar_rt_audit_oom_arm(0);
    CHECK(kovar_sqlite_blob_read(reader, 0, 8, bytes) == KOVAR_SQLITE_NOMEM);
    CHECK(kovar_rt_audit_oom_hits() == 1 && kovar_bytes_len(bytes) == 0);
    kovar_rt_audit_oom_disarm();
    CHECK(kovar_sqlite_blob_read(reader, 0, 8, bytes) == KOVAR_SQLITE_OK);
    CHECK(kovar_bytes_len(bytes) == 8);
    CHECK(kovar_sqlite_blob_read(reader, 8, 0, bytes) == KOVAR_SQLITE_OK);
    CHECK(kovar_sqlite_blob_read(reader, 7, 2, bytes) == KOVAR_SQLITE_RANGE);
    CHECK(kovar_sqlite_blob_read(reader, std::numeric_limits<int64_t>::max(), 1, bytes) == KOVAR_SQLITE_RANGE);

    constexpr std::array<unsigned char, 4> sample{0xab, 0, 0xcd, 0xef};
    std::memcpy(kovar_bytes_data(bytes), sample.data(), sample.size());
    kovar_bytes_commit(bytes, sample.size());
    CHECK(kovar_sqlite_blob_write(reader, 2, bytes) == KOVAR_SQLITE_READONLY);
    CHECK(kovar_sqlite_blob_write(writer, 5, bytes) == KOVAR_SQLITE_RANGE);
    kovar_rt_audit_oom_arm(0);
    CHECK(kovar_sqlite_blob_write(writer, 2, bytes) == KOVAR_SQLITE_NOMEM);
    CHECK(kovar_rt_audit_oom_hits() == 1);
    kovar_rt_audit_oom_disarm();
    CHECK(kovar_sqlite_blob_write(writer, 2, bytes) == KOVAR_SQLITE_OK);
    CHECK(kovar_sqlite_blob_close(writer) == KOVAR_SQLITE_OK);
    CHECK(kovar_sqlite_blob_read(reader, 2, 4, bytes) == KOVAR_SQLITE_OK);
    CHECK(std::memcmp(kovar_bytes_data(bytes), sample.data(), sample.size()) == 0);
    CHECK(kovar_sqlite_blob_close(reader) == KOVAR_SQLITE_OK);
    CHECK(scalar_text(db, "SELECT hex(x) FROM data") == "0000AB00CDEF0000");
    CHECK(kovar_sqlite_blob_bytes(writer) == KOVAR_SQLITE_CLOSED);

    exec(db, "BEGIN IMMEDIATE");
    const int64_t rollback = kovar_sqlite_blob_open(db, "main", "data", "x", 1, 1);
    CHECK(rollback && rollback != writer);
    CHECK(kovar_sqlite_blob_write(rollback, 0, bytes) == KOVAR_SQLITE_OK);
    kovar_rt_audit_oom_arm(0);
    CHECK(kovar_sqlite_blob_write(rollback, 4, bytes) == KOVAR_SQLITE_NOMEM);
    CHECK(kovar_rt_audit_oom_hits() == 1);
    CHECK(kovar_sqlite_close(db) == KOVAR_SQLITE_OK);
    kovar_rt_audit_oom_disarm();
    CHECK(!kovar_sqlite_blob_is_open(rollback));
    CHECK(kovar_sqlite_blob_read(rollback, 0, 4, bytes) == KOVAR_SQLITE_CLOSED);
    CHECK(kovar_sqlite_blob_write(rollback, 0, bytes) == KOVAR_SQLITE_CLOSED);
    CHECK(kovar_sqlite_blob_close(rollback) == KOVAR_SQLITE_CLOSED);
    kovar_bytes_destroy(bytes);
    initial.unchanged();

    const int64_t restored = open(path.c_str(), KOVAR_SQLITE_OPEN_READONLY);
    CHECK(scalar_text(restored, "SELECT hex(x) FROM data") == "0000AB00CDEF0000");
    CHECK(kovar_sqlite_close(restored) == KOVAR_SQLITE_OK);
    initial.unchanged();
}

void test_blob_close_contention(const fs::path& directory) {
    const Audit initial;
    const auto path = (directory / "blob-contention.db").string();
    const int64_t reader = open(path.c_str());
    CHECK(scalar_text(reader, "PRAGMA journal_mode=DELETE") == "delete");
    exec(reader, "CREATE TABLE data (id INTEGER PRIMARY KEY, value BLOB)");
    exec(reader, "INSERT INTO data VALUES(1, x'00')");

    const int64_t bytes = kovar_bytes_create_owned(1);
    CHECK(bytes && kovar_bytes_push(bytes, 42));
    for (bool close_database : {false, true}) {
        exec(reader, "BEGIN");
        CHECK(scalar_text(reader, "SELECT hex(value) FROM data") == "00"); // Holds SHARED until COMMIT.
        const int64_t writer = open(path.c_str());
        const int64_t blob = kovar_sqlite_blob_open(writer, "main", "data", "value", 1, 1);
        CHECK(blob && kovar_sqlite_get_autocommit(writer));
        CHECK(kovar_sqlite_blob_write(blob, 0, bytes) == KOVAR_SQLITE_OK);
        const int status = close_database ? kovar_sqlite_close(writer) : kovar_sqlite_blob_close(blob);
        CHECK(status == KOVAR_SQLITE_BUSY);
        CHECK(kovar_sqlite_is_open(writer) == !close_database);
        CHECK(!kovar_sqlite_blob_is_open(blob));
        CHECK(kovar_sqlite_blob_close(blob) == KOVAR_SQLITE_CLOSED);
        CHECK(kovar_sqlite_close(writer) == KOVAR_SQLITE_OK);
        exec(reader, "COMMIT");
        CHECK(scalar_text(reader, "SELECT hex(value) FROM data") == "00");
    }
    kovar_bytes_destroy(bytes);
    CHECK(kovar_sqlite_close(reader) == KOVAR_SQLITE_OK);
    initial.unchanged();
}

void test_close_reports_finalize_error() {
    const Audit initial;
    const int64_t db = open();
    exec(db, "CREATE TABLE data (value UNIQUE)");
    exec(db, "INSERT INTO data VALUES (1)");
    const int64_t stmt = prepare(db, "INSERT INTO data VALUES (1)");
    CHECK(kovar_sqlite_step(stmt) == unique_constraint);
    CHECK(prepare(db, "SELECT 1"));
    CHECK(kovar_sqlite_close(db) == unique_constraint);
    CHECK(!kovar_sqlite_is_open(db) && !kovar_sqlite_stmt_is_open(stmt));
    initial.unchanged();
}

} // namespace

int main() {
    if (kovar_sqlite_backend_status() == KOVAR_SQLITE_UNAVAILABLE) {
        std::cout << "SQLite3 runtime library unavailable\n";
        return 77;
    }
    const Audit audit;
    CHECK(audit.bytes == 0 && audit.handles == 0);
    test_typed_memory();
    test_sql_errors_and_scripts();
    test_single_statement_preflight();
    test_handle_reuse();
    test_named_parameters_and_interrupt();
    const TempDir temp;
    test_checkpoint_and_backup(temp.path);
    test_failed_backup_preserves_destination(temp.path);
    test_incremental_blob(temp.path);
    test_blob_close_contention(temp.path);
    test_close_reports_finalize_error();
    const auto path = (temp.path / "wal.sqlite3").string();
    test_wal_and_busy(path);
    test_oom_rollback(path);
    test_returning_rollback(path);
    audit.unchanged();
}
