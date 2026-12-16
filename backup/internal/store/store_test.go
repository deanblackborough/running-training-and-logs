package store

import (
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestANameIsMadeFromTheTimeInUTC(t *testing.T) {
	london := time.FixedZone("BST", 3600)
	moment := time.Date(2026, 11, 22, 10, 30, 15, 0, london) // 09:30:15 UTC
	if got := Name(moment); got != "runlog-20261122-093015.db" {
		t.Fatalf("Name = %q", got)
	}
}

func TestATimeIsReadFromTheNameInUTC(t *testing.T) {
	moment, ok := Moment("runlog-20261122-093015.db")
	want := time.Date(2026, 11, 22, 9, 30, 15, 0, time.UTC)
	if !ok || !moment.Equal(want) || moment.Location() != time.UTC {
		t.Fatalf("Moment = %v, %v", moment, ok)
	}
}

func TestANameThatOnlyLooksLikeABackupIsNotOne(t *testing.T) {
	for _, name := range []string{
		"runlog-20261399-999999.db", // not a time
		"runlog-20261122-093015",    // no extension
		"runlog-20261122-093015.db.part",
		".runlog-20261122-093015.db.part",
		"runlog-2026112-0930150.db",
		"notes.db",
		"status.json",
		"",
	} {
		if _, ok := Moment(name); ok {
			t.Errorf("%q was taken for a backup", name)
		}
	}
}

func TestBackupsAreListedNewestFirstAndOtherFilesAreIgnored(t *testing.T) {
	dir := t.TempDir()
	for _, name := range []string{
		"runlog-20261120-063000.db",
		"runlog-20261122-063000.db",
		"runlog-20261121-063000.db",
		"runlog-20261399-999999.db", // looks like one, is not
		"status.json",
		".runlog-20261123-063000.db.part",
		"notes.txt",
	} {
		if err := os.WriteFile(filepath.Join(dir, name), nil, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.Mkdir(filepath.Join(dir, "raw"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(filepath.Join(dir, "runlog-20261124-063000.db"), 0o700); err != nil { // a folder
		t.Fatal(err)
	}
	got, err := List(dir)
	if err != nil {
		t.Fatal(err)
	}
	var names []string
	for _, b := range got {
		names = append(names, b.Name)
	}
	want := []string{"runlog-20261122-063000.db", "runlog-20261121-063000.db", "runlog-20261120-063000.db"}
	if len(names) != len(want) {
		t.Fatalf("List = %v, want %v", names, want)
	}
	for i := range want {
		if names[i] != want[i] {
			t.Fatalf("List = %v, want %v", names, want)
		}
	}
	if got[0].Path != filepath.Join(dir, want[0]) {
		t.Errorf("Path = %q", got[0].Path)
	}
}

func TestAFolderThatIsNotThereHasNoBackups(t *testing.T) {
	got, err := List(filepath.Join(t.TempDir(), "nowhere"))
	if err != nil || len(got) != 0 {
		t.Fatalf("List = %v, %v", got, err)
	}
	if _, ok, err := Newest(filepath.Join(t.TempDir(), "nowhere")); ok || err != nil {
		t.Fatalf("Newest = %v, %v", ok, err)
	}
}

func TestTheNewestBackupIsFoundByItsNameNotItsFileTime(t *testing.T) {
	dir := t.TempDir()
	old := filepath.Join(dir, "runlog-20261101-063000.db")
	newer := filepath.Join(dir, "runlog-20261102-063000.db")
	for _, p := range []string{old, newer} {
		if err := os.WriteFile(p, nil, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	// A copy restored from somewhere else can have any file time at all.
	future := time.Now().Add(24 * time.Hour)
	if err := os.Chtimes(old, future, future); err != nil {
		t.Fatal(err)
	}
	got, ok, err := Newest(dir)
	if err != nil || !ok || got.Name != "runlog-20261102-063000.db" {
		t.Fatalf("Newest = %v, %v, %v", got, ok, err)
	}
}
