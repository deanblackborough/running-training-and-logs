// Package sqldb is the one place the program talks to SQLite: opening a database, counting every
// table's rows, and running its integrity check. It knows nothing about runlog's schema, so a
// migration in the app can never need a change here.
package sqldb

import (
	"database/sql"
	"errors"
	"fmt"
	"net/url"
	"path/filepath"
	"strings"

	"modernc.org/sqlite"
)

// BusyTimeoutMS is how long a statement waits for a lock another process holds, which the app
// does for a few milliseconds at a time when it commits.
const BusyTimeoutMS = 5000

// Mode is how a database is opened. Only ReadOnly is used on the live database. Neither mode
// creates a file that is not there.
type Mode string

const (
	ReadOnly  Mode = "ro" // never writes, even by accident
	ReadWrite Mode = "rw" // writes
)

func dsn(path string, mode Mode) (string, error) {
	abs, err := filepath.Abs(path)
	if err != nil {
		return "", err
	}
	query := url.Values{}
	query.Set("mode", string(mode))
	query.Set("_pragma", fmt.Sprintf("busy_timeout(%d)", BusyTimeoutMS))
	return (&url.URL{Scheme: "file", Path: abs, RawQuery: query.Encode()}).String(), nil
}

// Open opens a database with one connection. Nothing is read until the first statement, so a
// missing or damaged file shows up there.
func Open(path string, mode Mode) (*sql.DB, error) {
	name, err := dsn(path, mode)
	if err != nil {
		return nil, err
	}
	db, err := sql.Open("sqlite", name)
	if err != nil {
		return nil, err
	}
	db.SetMaxOpenConns(1)
	return db, nil
}

// Counts is the number of rows in every table, found by asking the database which tables it has.
func Counts(db *sql.DB) (map[string]int64, error) {
	names, err := tableNames(db)
	if err != nil {
		return nil, err
	}
	counts := make(map[string]int64, len(names))
	for _, name := range names {
		var n int64
		quoted := `"` + strings.ReplaceAll(name, `"`, `""`) + `"`
		if err := db.QueryRow("SELECT COUNT(*) FROM " + quoted).Scan(&n); err != nil {
			return nil, fmt.Errorf("counting %s: %w", name, err)
		}
		counts[name] = n
	}
	return counts, nil
}

// tableNames lists the tables the database has, leaving out SQLite's own. It is finished with its
// cursor before it returns, which matters: the connection is the only one, so another query could
// not run while the cursor was open.
func tableNames(db *sql.DB) ([]string, error) {
	rows, err := db.Query(
		`SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite\_%' ESCAPE '\' ORDER BY name`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var names []string
	for rows.Next() {
		var name string
		if err := rows.Scan(&name); err != nil {
			return nil, err
		}
		names = append(names, name)
	}
	return names, rows.Err()
}

// Integrity runs SQLite's integrity check. It returns nil only when SQLite's first answer is "ok",
// and says what the first complaint was otherwise.
func Integrity(db *sql.DB) error {
	var first string
	if err := db.QueryRow("PRAGMA integrity_check").Scan(&first); err != nil {
		return err
	}
	if first != "ok" {
		return &IntegrityError{First: first}
	}
	return nil
}

// IntegrityError is SQLite saying the file is readable but damaged. It is not the same as a file
// SQLite cannot read at all, which comes back as a plain error from the query.
type IntegrityError struct{ First string }

func (e *IntegrityError) Error() string {
	return "failed SQLite's integrity check: " + e.First
}

// IsReadOnly reports whether SQLite refused because it needed to write. On a read-only reader
// that means a crash left an unfinished write (a "hot journal") that it cannot roll back.
func IsReadOnly(err error) bool {
	var e *sqlite.Error
	return errors.As(err, &e) && e.Code()&0xff == 8 // SQLITE_READONLY, and its variants
}

// QuoteLiteral is a SQL string literal, for the one statement (VACUUM INTO) that takes a file
// name as an expression and is simplest to write out.
func QuoteLiteral(s string) string {
	return "'" + strings.ReplaceAll(s, "'", "''") + "'"
}
