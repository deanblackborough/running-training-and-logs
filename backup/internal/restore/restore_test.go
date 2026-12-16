package restore

import (
	"bytes"
	"database/sql"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"syscall"
	"testing"
	"time"

	"github.com/deanblackborough/running-training-and-logs/backup/internal/fsx"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/sqldb"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/status"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/testutil"
)

var base = time.Date(2026, 11, 1, 8, 0, 0, 0, time.UTC)

// aBackup makes a backup file (a database named like one) in a new folder.
func aBackup(t *testing.T) (folder, file string) {
	t.Helper()
	folder = t.TempDir()
	file = filepath.Join(folder, "runlog-20261122-093015.db")
	testutil.NewDB(t, file)
	return folder, file
}

func makeRaw(t *testing.T, root string) {
	t.Helper()
	for i, rel := range []string{"activities/101.json", "fit/101.fit", "profile.json"} {
		testutil.WriteFile(t, filepath.Join(root, rel), "content of "+rel, base.Add(time.Duration(i)*time.Minute))
	}
}

func clearHooks(t *testing.T) {
	t.Helper()
	t.Cleanup(func() { beforeCheck = nil; integrityCheck = sqldb.Integrity; publish = fsx.RenameNoReplace })
}

// ---------------------------------------------------------------- restoring

func TestABackupIsRestoredIntoAnEmptyDataFolder(t *testing.T) {
	_, file := aBackup(t)
	fresh := filepath.Join(t.TempDir(), "new-computer", "data")
	got, err := Restore(file, fresh, "")
	if err != nil {
		t.Fatal(err)
	}
	if got.Database != filepath.Join(fresh, "runlog.db") || got.Raw != nil {
		t.Fatalf("restored = %+v", got)
	}
	if want := testutil.Counts(t, file); !reflect.DeepEqual(got.Counts, want) || !reflect.DeepEqual(testutil.Counts(t, got.Database), want) {
		t.Fatalf("counts %v, restored database holds %v, backup %v", got.Counts, testutil.Counts(t, got.Database), want)
	}
	if notes := testutil.Notes(t, got.Database); fmt.Sprint(notes) != "[felt strong tired]" {
		t.Fatalf("notes = %v", notes) // the content came back, not only the count
	}
	if testutil.Mode(t, fresh) != 0o700 || testutil.Mode(t, got.Database) != 0o600 {
		t.Fatalf("modes: folder %o, database %o", testutil.Mode(t, fresh), testutil.Mode(t, got.Database))
	}
	if names := testutil.Names(t, fresh); len(names) != 1 {
		t.Fatalf("the data folder holds %v", names)
	}
}

func TestATableTheProgramHasNeverHeardOfComesBack(t *testing.T) {
	_, file := aBackup(t)
	got, err := Restore(file, t.TempDir(), "")
	if err != nil {
		t.Fatal(err)
	}
	if got.Counts["zzz_added_by_a_later_migration"] != 4 {
		t.Fatalf("counts = %v", got.Counts)
	}
}

func TestTheRawFilesComeBackWithIt(t *testing.T) {
	_, file := aBackup(t)
	rawCopy := filepath.Join(t.TempDir(), "raw")
	makeRaw(t, rawCopy)
	fresh := t.TempDir()
	got, err := Restore(file, fresh, rawCopy)
	if err != nil {
		t.Fatal(err)
	}
	if got.Raw == nil || got.Raw.Copied != 3 {
		t.Fatalf("raw = %+v", got.Raw)
	}
	if !reflect.DeepEqual(testutil.Tree(t, filepath.Join(fresh, "raw")), testutil.Tree(t, rawCopy)) {
		t.Fatal("the raw files differ")
	}
}

func TestADatabaseThatIsAlreadyThereIsNeverReplaced(t *testing.T) {
	_, file := aBackup(t)
	dataDir := t.TempDir()
	existing := filepath.Join(dataDir, "runlog.db")
	testutil.NewDB(t, existing)
	before, _ := os.ReadFile(existing)
	_, err := Restore(file, dataDir, "")
	if err == nil || !strings.Contains(err.Error(), "already a database") {
		t.Fatalf("err = %v", err)
	}
	if after, _ := os.ReadFile(existing); !bytes.Equal(before, after) {
		t.Fatal("the existing database was changed")
	}
}

func TestAMissingBackupIsRefusedAndLeavesNothingBehind(t *testing.T) {
	fresh := filepath.Join(t.TempDir(), "fresh")
	_, err := Restore(filepath.Join(t.TempDir(), "runlog-20261122-093015.db"), fresh, "")
	if err == nil || !strings.Contains(err.Error(), "no backup at") {
		t.Fatalf("err = %v", err)
	}
	if _, statErr := os.Stat(fresh); statErr == nil {
		t.Fatal("a data folder was made")
	}
}

func TestAFileThatIsNotADatabaseIsRefusedAndLeavesNothingBehind(t *testing.T) {
	notDB := filepath.Join(t.TempDir(), "runlog-20261122-093015.db")
	if err := os.WriteFile(notDB, bytes.Repeat([]byte("this is not a database at all"), 50), 0o600); err != nil {
		t.Fatal(err)
	}
	fresh := filepath.Join(t.TempDir(), "fresh")
	_, err := Restore(notDB, fresh, "")
	if err == nil || !strings.Contains(err.Error(), "not a database runlog can read") {
		t.Fatalf("err = %v", err)
	}
	if _, statErr := os.Stat(filepath.Join(fresh, "runlog.db")); statErr == nil {
		t.Fatal("a database was left behind")
	}
}

func TestABackupThatFailsTheIntegrityCheckIsNotUsed(t *testing.T) {
	clearHooks(t)
	_, file := aBackup(t)
	integrityCheck = func(*sql.DB) error { return &sqldb.IntegrityError{First: "row 5 missing from index i"} }
	fresh := filepath.Join(t.TempDir(), "fresh")
	_, err := Restore(file, fresh, "")
	if err == nil || !strings.Contains(err.Error(), "failed SQLite's integrity check") {
		t.Fatalf("err = %v", err)
	}
	if _, statErr := os.Stat(filepath.Join(fresh, "runlog.db")); statErr == nil {
		t.Fatal("a database was left behind")
	}
}

func TestARestoreThatDoesNotHoldTheSameRowsIsDeletedNotKept(t *testing.T) {
	clearHooks(t)
	_, file := aBackup(t)
	beforeCheck = func(part string) { testutil.Exec(t, part, "DELETE FROM enrichments") }
	fresh := t.TempDir()
	_, err := Restore(file, fresh, "")
	if err == nil || !strings.Contains(err.Error(), "does not hold the same rows") {
		t.Fatalf("err = %v", err)
	}
	if names := testutil.Names(t, fresh); len(names) != 0 {
		t.Fatalf("left behind: %v", names)
	}
}

func TestARestoreThatCannotBeWrittenSaysSoAndLeavesNoHalfDatabase(t *testing.T) {
	testutil.SkipIfRoot(t)
	_, file := aBackup(t)

	t.Run("the data folder cannot be made", func(t *testing.T) {
		parent := t.TempDir()
		if err := os.Chmod(parent, 0o500); err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { os.Chmod(parent, 0o700) })
		_, err := Restore(file, filepath.Join(parent, "data"), "")
		if err == nil || !strings.Contains(err.Error(), "could not make") {
			t.Fatalf("err = %v", err)
		}
	})
	t.Run("the data folder cannot be written", func(t *testing.T) {
		dataDir := t.TempDir()
		if err := os.Chmod(dataDir, 0o500); err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { os.Chmod(dataDir, 0o700) })
		_, err := Restore(file, dataDir, "")
		if err == nil || !strings.Contains(err.Error(), "could not write") {
			t.Fatalf("err = %v", err)
		}
		if names := testutil.Names(t, dataDir); len(names) != 0 {
			t.Fatalf("left behind: %v", names)
		}
	})
}

// ---------------------------------------------------------------- finding a backup

func TestFindTakesAFileAsItIs(t *testing.T) {
	_, file := aBackup(t)
	got, err := Find(file)
	if err != nil || got != (Found{Backup: file}) {
		t.Fatalf("Find = %+v, %v", got, err)
	}
}

func TestFindTakesTheNewestInAFolderAndItsRawFolder(t *testing.T) {
	folder := t.TempDir()
	for _, name := range []string{"runlog-20261120-063000.db", "runlog-20261122-063000.db", "runlog-20261121-063000.db"} {
		testutil.NewDB(t, filepath.Join(folder, name))
	}
	got, err := Find(folder)
	if err != nil || got.Backup != filepath.Join(folder, "runlog-20261122-063000.db") || got.Raw != "" {
		t.Fatalf("Find = %+v, %v", got, err)
	}
	makeRaw(t, filepath.Join(folder, "raw"))
	got, err = Find(folder)
	if err != nil || got.Raw != filepath.Join(folder, "raw") {
		t.Fatalf("Find = %+v, %v", got, err)
	}
}

func TestFindSaysWhenThereIsNothing(t *testing.T) {
	if _, err := Find(t.TempDir()); err == nil || !strings.Contains(err.Error(), "no backup (runlog-YYYYMMDD-HHMMSS.db)") {
		t.Fatalf("an empty folder: %v", err)
	}
	if _, err := Find(filepath.Join(t.TempDir(), "nowhere")); err == nil || !strings.Contains(err.Error(), "no backup at") {
		t.Fatalf("a place that is not there: %v", err)
	}
}

// ---------------------------------------------------------------- verify

// aDestination makes a destination: a backup, its raw folder and the status file a run would write.
func aDestination(t *testing.T) (dest, backup string) {
	t.Helper()
	dest = t.TempDir()
	backup = filepath.Join(dest, "runlog-20261122-063000.db")
	testutil.NewDB(t, backup)
	makeRaw(t, filepath.Join(dest, "raw"))
	err := status.Write(dest, status.Status{
		Finished: base, OK: true, Backup: filepath.Base(backup), Rows: testutil.Counts(t, backup),
	})
	if err != nil {
		t.Fatal(err)
	}
	return dest, backup
}

func TestAGoodBackupVerifiesAndTheOutcomeIsRecorded(t *testing.T) {
	dest, _ := aDestination(t)
	at := base.Add(24 * time.Hour)
	got, err := Verify(dest, at)
	if err != nil || !got.OK || got.Backup != "runlog-20261122-063000.db" {
		t.Fatalf("Verify = %+v, %v", got, err)
	}
	st, err := status.Read(dest)
	if err != nil || st.Verify == nil || !st.Verify.OK || !st.Verify.Finished.Equal(at) {
		t.Fatalf("recorded %+v, %v", st.Verify, err)
	}
	if !st.OK || st.Backup != "runlog-20261122-063000.db" {
		t.Fatalf("the rest of the status was disturbed: %+v", st)
	}
}

func TestVerifyLeavesNothingBehind(t *testing.T) {
	dest, _ := aDestination(t)
	before := fmt.Sprint(testutil.Names(t, dest))
	scratch := t.TempDir()
	t.Setenv("TMPDIR", scratch)
	if _, err := Verify(dest, base); err != nil {
		t.Fatal(err)
	}
	if after := fmt.Sprint(testutil.Names(t, dest)); after != before {
		t.Fatalf("the destination changed: %s -> %s", before, after)
	}
	if names := testutil.Names(t, scratch); len(names) != 0 {
		t.Fatalf("the temporary folder was left: %v", names)
	}
}

func TestADamagedBackupFailsVerifyAndTheFailureIsRecorded(t *testing.T) {
	dest, backup := aDestination(t)
	if err := os.WriteFile(backup, bytes.Repeat([]byte("damaged "), 2000), 0o600); err != nil {
		t.Fatal(err)
	}
	got, err := Verify(dest, base)
	if err == nil || got.OK || got.Problem == "" {
		t.Fatalf("Verify = %+v, %v", got, err)
	}
	st, _ := status.Read(dest)
	if st.Verify == nil || st.Verify.OK || st.Verify.Problem == "" {
		t.Fatalf("recorded %+v", st.Verify)
	}
}

func TestABackupThatChangedAfterItWasMadeFailsVerify(t *testing.T) {
	dest, backup := aDestination(t)
	testutil.Exec(t, backup, "DELETE FROM activities") // the file is still sound, but not what was backed up
	_, err := Verify(dest, base)
	if err == nil || !strings.Contains(err.Error(), "changed since it was made") {
		t.Fatalf("err = %v", err)
	}
}

func TestVerifyOfAFolderWithNoStatusFileWritesNone(t *testing.T) {
	folder, _ := aBackup(t)
	if _, err := Verify(folder, base); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(folder, status.File)); err == nil {
		t.Fatal("a status file was made by a verify")
	}
}

func TestVerifyOfAFolderWithNoBackupFails(t *testing.T) {
	if _, err := Verify(t.TempDir(), base); err == nil {
		t.Fatal("an empty folder verified")
	}
}

// The same guard, for the one that matters most: a database that is there is never replaced. If
// the data folder cannot be looked into, that is not the same as "no database", so it refuses.
func TestADataFolderThatCannotBeLookedIntoIsRefusedNotAssumedEmpty(t *testing.T) {
	testutil.SkipIfRoot(t)
	_, file := aBackup(t)
	dataDir := t.TempDir()
	existing := filepath.Join(dataDir, "runlog.db")
	testutil.NewDB(t, existing)
	before, _ := os.ReadFile(existing)
	if err := os.Chmod(dataDir, 0o000); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chmod(dataDir, 0o700) })

	_, err := Restore(file, dataDir, "")

	if err == nil || !strings.Contains(err.Error(), "could not check whether") ||
		!strings.Contains(err.Error(), "permission denied") || !strings.Contains(err.Error(), "nothing was restored") {
		t.Fatalf("err = %v", err)
	}
	_ = os.Chmod(dataDir, 0o700)
	if after, _ := os.ReadFile(existing); !bytes.Equal(before, after) {
		t.Fatal("the existing database was changed")
	}
	if names := testutil.Names(t, dataDir); len(names) != 1 || names[0] != "runlog.db" {
		t.Fatalf("something else was left behind: %v", names)
	}
}

// The "is there already a database?" check is made first, and the copy, its check and its flush
// all happen after it. Something can create runlog.db in that gap (the app starting, init-db). The
// last step has to be the one that refuses to replace it, because the check at the top has gone
// stale by then.
func TestADatabaseThatAppearsWhileTheRestoreIsRunningIsNotReplaced(t *testing.T) {
	clearHooks(t)
	folder, file := aBackup(t)
	raw := filepath.Join(folder, "raw")
	makeRaw(t, raw)
	dataDir := t.TempDir()
	existing := filepath.Join(dataDir, "runlog.db")
	const theirs = "written by another process while the restore was running"
	beforeCheck = func(string) {
		if err := os.WriteFile(existing, []byte(theirs), 0o600); err != nil {
			t.Error(err)
		}
	}

	_, err := Restore(file, dataDir, raw)

	if err == nil || !strings.Contains(err.Error(), "appeared") || !strings.Contains(err.Error(), "nothing was replaced") {
		t.Fatalf("err = %v", err)
	}
	if got, _ := os.ReadFile(existing); string(got) != theirs {
		t.Fatalf("the database that appeared was replaced: %q", got)
	}
	if names := testutil.Names(t, dataDir); len(names) != 1 || names[0] != "runlog.db" {
		t.Fatalf("something else was left behind (a temporary file, or raw files): %v", names)
	}
}

// The last step makes a hard link, so a restore into a disk that cannot make one stops, says why and
// what to do, and leaves the data folder as it found it.
func TestARestoreOntoADiskThatCannotMakeLinksSaysSoAndLeavesNothingBehind(t *testing.T) {
	clearHooks(t)
	publish = func(part, target string) error {
		return fmt.Errorf("%w: %v", fsx.ErrNoLinks, syscall.EPERM)
	}
	_, file := aBackup(t)
	dataDir := t.TempDir()

	_, err := Restore(file, dataDir, "")

	for _, want := range []string{"could not write", "cannot make hard links", "operation not permitted", "move runlog.db into place"} {
		if err == nil || !strings.Contains(err.Error(), want) {
			t.Fatalf("want %q in: %v", want, err)
		}
	}
	if names := testutil.Names(t, dataDir); len(names) != 0 {
		t.Fatalf("something was left in the data folder: %v", names)
	}
}
