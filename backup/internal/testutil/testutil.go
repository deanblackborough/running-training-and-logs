// Package testutil holds what the tests share: made-up databases and folders to compare. Nothing
// here is real data, and nothing here is used by the program itself.
package testutil

import (
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/deanblackborough/running-training-and-logs/backup/internal/fsx"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/sqldb"
)

// NewDB makes a small database at path with two tables that look like the app's and a third the
// program has never heard of, which is there to prove nothing depends on a list of tables.
func NewDB(t *testing.T, path string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	Exec(t, path, `CREATE TABLE activities (id INTEGER PRIMARY KEY, name TEXT NOT NULL)`)
	Exec(t, path, `CREATE TABLE enrichments (id INTEGER PRIMARY KEY, activity_id INTEGER NOT NULL, note TEXT)`)
	Exec(t, path, `CREATE TABLE zzz_added_by_a_later_migration (x INTEGER)`)
	Exec(t, path, `INSERT INTO activities (name) VALUES ('Easy run'), ('Hill reps')`)
	Exec(t, path, `INSERT INTO enrichments (activity_id, note) VALUES (1, 'felt strong'), (2, NULL), (2, 'tired')`)
	Exec(t, path, `INSERT INTO zzz_added_by_a_later_migration (x) VALUES (1), (2), (3), (4)`)
}

// Exec runs a statement on the database at path, creating it if it is not there. (An empty file
// is a valid, empty SQLite database, and the program's own opening never creates one.)
func Exec(t *testing.T, path, query string, args ...any) {
	t.Helper()
	exists, err := fsx.Exists(path)
	if err != nil {
		t.Fatal(err)
	}
	if !exists {
		if err := os.WriteFile(path, nil, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	db, err := sqldb.Open(path, sqldb.ReadWrite)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	if _, err := db.Exec(query, args...); err != nil {
		t.Fatalf("%s: %v", query, err)
	}
}

// Counts is the rows in every table of the database at path.
func Counts(t *testing.T, path string) map[string]int64 {
	t.Helper()
	db, err := sqldb.Open(path, sqldb.ReadOnly)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	counts, err := sqldb.Counts(db)
	if err != nil {
		t.Fatal(err)
	}
	return counts
}

// Notes is the enrichment notes in the database at path, to show the content came across and not
// only the count.
func Notes(t *testing.T, path string) []string {
	t.Helper()
	db, err := sqldb.Open(path, sqldb.ReadOnly)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	rows, err := db.Query(`SELECT note FROM enrichments WHERE note IS NOT NULL ORDER BY note`)
	if err != nil {
		t.Fatal(err)
	}
	defer rows.Close()
	var notes []string
	for rows.Next() {
		var n string
		if err := rows.Scan(&n); err != nil {
			t.Fatal(err)
		}
		notes = append(notes, n)
	}
	return notes
}

// Mode is a file's or folder's permission bits.
func Mode(t *testing.T, path string) os.FileMode {
	t.Helper()
	info, err := os.Stat(path)
	if err != nil {
		t.Fatal(err)
	}
	return info.Mode().Perm()
}

// WriteFile writes a file (making its folders) and sets its modification time.
func WriteFile(t *testing.T, path, content string, mtime time.Time) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(content), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.Chtimes(path, mtime, mtime); err != nil {
		t.Fatal(err)
	}
}

// Tree lists every file under dir, by relative path, with its content.
func Tree(t *testing.T, dir string) map[string]string {
	t.Helper()
	files := map[string]string{}
	err := filepath.WalkDir(dir, func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if d.Type().IsRegular() {
			data, err := os.ReadFile(path)
			if err != nil {
				return err
			}
			rel, _ := filepath.Rel(dir, path)
			files[rel] = string(data)
		}
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	return files
}

// Names lists the entries directly in dir, sorted by the file system.
func Names(t *testing.T, dir string) []string {
	t.Helper()
	entries, err := os.ReadDir(dir)
	if err != nil {
		t.Fatal(err)
	}
	var names []string
	for _, e := range entries {
		names = append(names, e.Name())
	}
	return names
}

// SkipIfRoot skips a test that needs file permissions to be enforced, which root ignores.
func SkipIfRoot(t *testing.T) {
	t.Helper()
	if os.Geteuid() == 0 {
		t.Skip("running as root, which ignores file permissions")
	}
}

// CrashedDB makes the files a crash would leave behind: a database that was being written to, with
// its journal. It copies them while a transaction is still open (so they have no lock and no
// owner, as after a crash) and then lets the transaction go. It returns the copy's path, and what
// had been committed before the crash.
func CrashedDB(t *testing.T) (path string, committed map[string]int64) {
	t.Helper()
	live := filepath.Join(t.TempDir(), "live", "runlog.db")
	NewDB(t, live)
	committed = Counts(t, live)

	db, err := sqldb.Open(live, sqldb.ReadWrite)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	if _, err := db.Exec("PRAGMA cache_size = 10"); err != nil { // a small cache spills to the file
		t.Fatal(err)
	}
	tx, err := db.Begin()
	if err != nil {
		t.Fatal(err)
	}
	blob := strings.Repeat("y", 2000)
	for i := 0; i < 2000; i++ {
		if _, err := tx.Exec("INSERT INTO enrichments (activity_id, note) VALUES (1, ?)", blob); err != nil {
			t.Fatal(err)
		}
	}
	crash := filepath.Join(t.TempDir(), "crashed")
	if err := os.Mkdir(crash, 0o700); err != nil {
		t.Fatal(err)
	}
	for _, suffix := range []string{"", "-journal"} {
		data, err := os.ReadFile(live + suffix)
		if err != nil {
			t.Fatalf("no %q to copy: the transaction did not reach the disk: %v", suffix, err)
		}
		if err := os.WriteFile(filepath.Join(crash, "runlog.db"+suffix), data, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	tx.Rollback()
	return filepath.Join(crash, "runlog.db"), committed
}
