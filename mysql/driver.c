// One statement per connection. All pointers retained by libmysqlclient
// refer to C-owned storage until bf_mysql_reset closes the statement.
#include <mysql/mysql.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    MYSQL *db;
    MYSQL_STMT *stmt;
    MYSQL_BIND *params, *fields;
    MYSQL_RES *meta;
    MYSQL_FIELD *columns;
    char (*scratch)[64];
    unsigned long count;
    unsigned int width;
} Connection;

Connection *bf_mysql_open(const char *host, uint32_t port, const char *socket,
                          const char *user, const char *password, const char *database,
                          uint32_t *code, size_t size) {
    if (!size) return NULL;
    Connection *c = calloc(1, sizeof *c);
    if (!c) return NULL;
    c->db = mysql_init(NULL);
    if (!c->db) { free(c); return NULL; }
    if (mysql_options(c->db, MYSQL_SET_CHARSET_NAME, "utf8mb4") ||
        !mysql_real_connect(c->db, *socket ? "localhost" : host, user, password,
                            database, port, *socket ? socket : NULL, 0)) {
        *code = mysql_errno(c->db);
        mysql_close(c->db);
        free(c);
        return NULL;
    }
    return c;
}

void bf_mysql_reset(Connection *c) {
    if (c->stmt) mysql_stmt_close(c->stmt);
    if (c->meta) mysql_free_result(c->meta);
    if (c->params)
        for (unsigned long i = 0; i < c->count; i++) free(c->params[i].buffer);
    free(c->params);
    free(c->fields);
    free(c->scratch);
    c->scratch = NULL;
    c->stmt = NULL;
    c->meta = NULL;
    c->columns = NULL;
    c->params = c->fields = NULL;
    c->count = c->width = 0;
}

void bf_mysql_close(Connection *c) {
    bf_mysql_reset(c);
    mysql_close(c->db);
    free(c);
}

// Negative codes are local failures. Positive codes come from the client.
static int32_t failure(Connection *c) {
    unsigned int n = c->stmt ? mysql_stmt_errno(c->stmt) : mysql_errno(c->db);
    return n ? (int32_t)n : -1;
}

int32_t bf_mysql_prepare(Connection *c, const char *sql, size_t len, uint64_t count) {
    c->stmt = mysql_stmt_init(c->db);
    if (!c->stmt || mysql_stmt_prepare(c->stmt, sql, len)) return failure(c);
    c->count = mysql_stmt_param_count(c->stmt);
    if (c->count != count) return -2;
    if (count && !(c->params = calloc(count, sizeof *c->params))) return -1;
    return 0;
}

int32_t bf_mysql_bind(Connection *c, uint64_t i, uint8_t kind, int64_t integer,
                      double real, const void *data, size_t len) {
    if (i >= c->count) return -2;
    MYSQL_BIND *b = &c->params[i];
    switch (kind) {
    case 0: b->buffer_type = MYSQL_TYPE_NULL; return 0;
    case 1: b->buffer_type = MYSQL_TYPE_LONGLONG; data = &integer; len = sizeof integer; break;
    case 2: b->buffer_type = MYSQL_TYPE_DOUBLE; data = &real; len = sizeof real; break;
    case 3: b->buffer_type = MYSQL_TYPE_STRING; break;
    case 4: b->buffer_type = MYSQL_TYPE_BLOB; break;
    default: return -1;
    }
    b->buffer_length = len;
    b->buffer = malloc(len ? len : 1);
    if (!b->buffer) return -1;
    if (len) memcpy(b->buffer, data, len);
    return 0;
}

int32_t bf_mysql_execute(Connection *c) {
    if ((c->count && mysql_stmt_bind_param(c->stmt, c->params)) ||
        mysql_stmt_execute(c->stmt)) return failure(c);
    c->width = mysql_stmt_field_count(c->stmt);
    if (!c->width) return 0;
    // Parameters can change the actual result types after preparation.
    c->meta = mysql_stmt_result_metadata(c->stmt);
    if (!c->meta || mysql_num_fields(c->meta) != c->width) return -1;
    c->columns = mysql_fetch_fields(c->meta);
    if (!c->columns) return -1;
    c->fields = calloc(c->width, sizeof *c->fields);
    // Some client libraries only report the converted floating-point
    // length when the initial fetch has room for the formatted number.
    c->scratch = calloc(c->width, sizeof *c->scratch);
    if (!c->fields || !c->scratch) return -1;
    // Fetch lengths first, then each non-NULL cell into an exact-sized Blood buffer.
    for (unsigned i = 0; i < c->width; i++) {
        MYSQL_BIND *b = &c->fields[i];
        b->buffer_type = MYSQL_TYPE_STRING;
        b->buffer = c->scratch[i];
        b->buffer_length = sizeof *c->scratch;
        b->length = &b->length_value;
        b->is_null = &b->is_null_value;
    }
    if (mysql_stmt_bind_result(c->stmt, c->fields)) return failure(c);
    return 0;
}

uint64_t bf_mysql_width(Connection *c) { return c->width; }
uint64_t bf_mysql_changes(Connection *c) { return mysql_stmt_affected_rows(c->stmt); }
uint64_t bf_mysql_insert_id(Connection *c) { return mysql_stmt_insert_id(c->stmt); }

// Column definitions for the executed statement.
// A type number is MySQL's own `enum_field_types` and the flags are its field flag bits; both are
// returned as a wide signed number so that -1 can say "this statement reports no such column"
// without colliding with a legitimate 0 (DECIMAL) or a set flag bit.
static MYSQL_FIELD *column(Connection *c, uint64_t i) {
    if (!c->columns || !c->meta || i >= mysql_num_fields(c->meta)) return NULL;
    return &c->columns[i];
}

uint64_t bf_mysql_column_count(Connection *c) {
    return c->meta ? mysql_num_fields(c->meta) : 0;
}

int64_t bf_mysql_column_type(Connection *c, uint64_t i) {
    MYSQL_FIELD *f = column(c, i);
    return f ? (int64_t)f->type : -1;
}

int64_t bf_mysql_column_flags(Connection *c, uint64_t i) {
    MYSQL_FIELD *f = column(c, i);
    return f ? (int64_t)f->flags : -1;
}

// Bytes of the column name, excluding the terminator MySQL keeps there. -1 for no such column.
int64_t bf_mysql_column_name_size(Connection *c, uint64_t i) {
    MYSQL_FIELD *f = column(c, i);
    const char *name = f ? (const char *)f->name : NULL;
    return name ? (int64_t)strlen(name) : (f ? 0 : -1);
}

// Copies exactly the reported name length, refusing a short buffer instead of truncating a label,
// because a truncated label would read as a column the statement never named.
int32_t bf_mysql_column_name(Connection *c, uint64_t i, void *data, size_t len) {
    int64_t need = bf_mysql_column_name_size(c, i);
    if (need < 0 || (uint64_t)len < (uint64_t)need) return -2;
    if (need) memcpy(data, column(c, i)->name, (size_t)need);
    return 0;
}

int32_t bf_mysql_next(Connection *c) {
    int rc = mysql_stmt_fetch(c->stmt);
    if (rc == MYSQL_NO_DATA) return -3;
    if (rc == MYSQL_DATA_TRUNCATED || rc == 0) return 0;
    return failure(c);
}

int64_t bf_mysql_size(Connection *c, uint64_t i) {
    MYSQL_BIND *b = &c->fields[i];
    return *b->is_null ? -1 : (int64_t)*b->length;
}

int32_t bf_mysql_read(Connection *c, uint64_t i, void *data, size_t len) {
    if (len < sizeof *c->scratch) {
        memcpy(data, c->scratch[i], len);
        return 0;
    }
    MYSQL_BIND b = {0};
    b.buffer_type = MYSQL_TYPE_STRING;
    b.buffer = data;
    b.buffer_length = len;
    return mysql_stmt_fetch_column(c->stmt, &b, i, 0) ? failure(c) : 0;
}

// START TRANSACTION cannot be prepared on MySQL 8.0. Only fixed control
// statements use the text protocol.
int32_t bf_mysql_transaction(Connection *c, uint8_t operation) {
    int rc;
    switch (operation) {
    case 0: rc = mysql_query(c->db, "START TRANSACTION"); break;
    case 1: rc = mysql_commit(c->db); break;
    case 2: rc = mysql_rollback(c->db); break;
    default: return -1;
    }
    return rc ? failure(c) : 0;
}
