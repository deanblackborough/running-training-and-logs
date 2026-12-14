package sqldb

import (
	"errors"
	"fmt"
	"maps"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func newDB(t *testing.T, statements ...string) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "a folder with spaces", "x?y#z.db") // awkward on purpose
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, nil, 0o600); err != nil { // an empty file is an empty database
		t.Fatal(err)
	}
	db, err := Open(path, ReadWrite)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	for _, s := range statements {
		if _, err := db.Exec(s); err != nil {
			t.Fatalf("%s: %v", s, err)
		}
	}
	return path
}

func TestEveryTableIsCountedWhateverItIsCalled(t *testing.T) {
	path := newDB(t,
		`CREATE TABLE activities (id INTEGER)`,
		`CREATE TABLE "weird ""name"" table" (x)`,
		`CREATE TABLE "select" (x)`,
		`CREATE TABLE sqlitefoo (x)`, // starts like an internal table but is not one
		`CREATE TABLE emptytable (x)`,
		`INSERT INTO activities VALUES (1), (2), (3)`,
		`INSERT INTO "weird ""name"" table" VALUES (1)`,
		`INSERT INTO sqlitefoo VALUES (1), (2)`,
		`CREATE TABLE seq (id INTEGER PRIMARY KEY AUTOINCREMENT)`, // makes sqlite_sequence
		`INSERT INTO seq DEFAULT VALUES`,
	)
	db, err := Open(path, ReadOnly)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	got, err := Counts(db)
	if err != nil {
		t.Fatal(err)
	}
	want := map[string]int64{"activities": 3, `weird "name" table`: 1, "select": 0, "sqlitefoo": 2, "emptytable": 0, "seq": 1}
	if !maps.Equal(got, want) {
		t.Fatalf("got %v, want %v", got, want)
	}
	if _, internal := got["sqlite_sequence"]; internal {
		t.Fatal("an internal table was counted")
	}
}

func TestReadOnlyReallyRefusesToWrite(t *testing.T) {
	path := newDB(t, `CREATE TABLE t (x)`)
	db, err := Open(path, ReadOnly)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	if _, err := db.Exec(`INSERT INTO t VALUES (1)`); err == nil {
		t.Fatal("a read-only connection wrote")
	} else if !IsReadOnly(err) {
		t.Fatalf("the refusal was not recognised as a read-only one: %v", err)
	}
}

func TestReadWriteNeverCreatesAFile(t *testing.T) {
	path := filepath.Join(t.TempDir(), "nothing.db")
	db, err := Open(path, ReadWrite)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	if _, err := Counts(db); err == nil {
		t.Fatal("counted the tables of a file that is not there")
	}
	if _, err := os.Stat(path); err == nil {
		t.Fatal("a database file was created")
	}
	ro, _ := Open(path, ReadOnly)
	defer ro.Close()
	if _, err := Counts(ro); err == nil {
		t.Fatal("a missing file was read")
	}
}

func TestIntegrityIsNilForASoundDatabaseAndTypedForADamagedOne(t *testing.T) {
	path := newDB(t, `CREATE TABLE t (x)`, `INSERT INTO t VALUES (1)`)
	db, _ := Open(path, ReadOnly)
	defer db.Close()
	if err := Integrity(db); err != nil {
		t.Fatal(err)
	}

	notDB := filepath.Join(t.TempDir(), "x.db")
	if err := os.WriteFile(notDB, []byte(strings.Repeat("not sqlite ", 800)), 0o600); err != nil {
		t.Fatal(err)
	}
	bad, _ := Open(notDB, ReadOnly)
	defer bad.Close()
	err := Integrity(bad)
	var damaged *IntegrityError
	if err == nil || errors.As(err, &damaged) {
		t.Fatalf("a file that is not a database should be a plain error, got %T %v", err, err)
	}
}

func TestADatabaseThatOpensButIsDamagedIsReportedWithSQLitesFirstComplaint(t *testing.T) {
	// Damage one page at a time. Which pages matter depends on the file's layout, and a page of
	// unused space can be damaged without anything being wrong, so some pages pass. The point is
	// that a damaged page SQLite can still open is reported as a damaged database, and that what
	// it complained about is in the message.
	var reported int
	for page := 2; page <= 8; page++ {
		path := newDB(t, `PRAGMA page_size = 1024`, `CREATE TABLE t (x INTEGER, y TEXT)`, `CREATE INDEX i ON t (y)`)
		db, err := Open(path, ReadWrite)
		if err != nil {
			t.Fatal(err)
		}
		tx, _ := db.Begin()
		for i := 0; i < 400; i++ {
			if _, err := tx.Exec(`INSERT INTO t VALUES (?, ?)`, i, fmt.Sprintf("row number %d", i)); err != nil {
				t.Fatal(err)
			}
		}
		if err := tx.Commit(); err != nil {
			t.Fatal(err)
		}
		db.Close()

		data, err := os.ReadFile(path)
		if err != nil || len(data) < page*1024 {
			t.Fatalf("the test database is too small: %d bytes, %v", len(data), err)
		}
		for i := 0; i < 40; i++ {
			data[(page-1)*1024+800+i] ^= 0xFF
		}
		if err := os.WriteFile(path, data, 0o600); err != nil {
			t.Fatal(err)
		}

		ro, _ := Open(path, ReadOnly)
		err = Integrity(ro)
		ro.Close()
		var damaged *IntegrityError
		if errors.As(err, &damaged) {
			reported++
			if damaged.First == "" || damaged.First == "ok" || !strings.Contains(err.Error(), damaged.First) {
				t.Errorf("page %d: First = %q, message = %q", page, damaged.First, err)
			}
		}
	}
	if reported == 0 {
		t.Fatal("no damaged page was reported as damage")
	}
}

func TestIsReadOnlyIsFalseForOtherErrors(t *testing.T) {
	if IsReadOnly(nil) || IsReadOnly(errors.New("something else")) {
		t.Fatal("misidentified")
	}
}

func TestQuoteLiteral(t *testing.T) {
	if got := QuoteLiteral(`/data/it's "here".db`); got != `'/data/it''s "here".db'` {
		t.Fatalf("got %s", got)
	}
}

func TestAPathWithQuotesAndSpacesCanBeUsedForVacuumInto(t *testing.T) {
	path := newDB(t, `CREATE TABLE t (x)`, `INSERT INTO t VALUES (1)`)
	db, _ := Open(path, ReadOnly)
	defer db.Close()
	target := filepath.Join(t.TempDir(), "it's a folder", "copy.db")
	if err := os.MkdirAll(filepath.Dir(target), 0o700); err != nil {
		t.Fatal(err)
	}
	if _, err := db.Exec("VACUUM INTO " + QuoteLiteral(target)); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(target); err != nil {
		t.Fatal(err)
	}
}
