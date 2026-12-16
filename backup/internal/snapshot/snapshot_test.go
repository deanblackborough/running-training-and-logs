package snapshot

import (
	"bytes"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/deanblackborough/running-training-and-logs/backup/internal/sqldb"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/testutil"
)

var now = time.Date(2026, 11, 22, 9, 30, 15, 0, time.UTC)

func newSource(t *testing.T) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "data", "runlog.db")
	testutil.NewDB(t, path)
	return path
}

func noPause(t *testing.T) {
	t.Helper()
	was := pause
	pause = 0
	t.Cleanup(func() { pause = was })
}

func clearHooks(t *testing.T) {
	t.Helper()
	t.Cleanup(func() { afterCopy, beforeCheck = nil, nil })
}

func TestTheBackupHoldsTheSameRowsAndContent(t *testing.T) {
	src := newSource(t)
	dest := filepath.Join(t.TempDir(), "backups")
	res, err := Take(src, dest, now)
	if err != nil {
		t.Fatal(err)
	}
	if filepath.Base(res.Path) != "runlog-20261122-093015.db" {
		t.Fatalf("named %s", res.Path)
	}
	want := testutil.Counts(t, src)
	if got := testutil.Counts(t, res.Path); fmt.Sprint(got) != fmt.Sprint(want) {
		t.Fatalf("copy holds %v, source %v", got, want)
	}
	if fmt.Sprint(res.Counts) != fmt.Sprint(want) {
		t.Fatalf("Result.Counts = %v", res.Counts)
	}
	if notes := testutil.Notes(t, res.Path); fmt.Sprint(notes) != "[felt strong tired]" {
		t.Fatalf("notes = %v", notes) // the actual content came across, not just the count
	}
	if res.Attempts != 1 || res.Recovered {
		t.Fatalf("attempts %d, recovered %v", res.Attempts, res.Recovered)
	}
}

func TestATableTheProgramHasNeverHeardOfIsCountedAndCopied(t *testing.T) {
	src := newSource(t)
	res, err := Take(src, t.TempDir(), now)
	if err != nil {
		t.Fatal(err)
	}
	if res.Counts["zzz_added_by_a_later_migration"] != 4 {
		t.Fatalf("counts = %v", res.Counts)
	}
}

func TestTheBackupIsASeparateCopy(t *testing.T) {
	src := newSource(t)
	res, err := Take(src, t.TempDir(), now)
	if err != nil {
		t.Fatal(err)
	}
	testutil.Exec(t, src, "DELETE FROM enrichments")
	if got := testutil.Counts(t, res.Path)["enrichments"]; got != 3 {
		t.Fatalf("a later change reached the backup: %d rows", got)
	}
}

func TestItWorksWhileAnotherConnectionHasTheDatabaseOpen(t *testing.T) {
	src := newSource(t)
	other, err := sqldb.Open(src, sqldb.ReadWrite)
	if err != nil {
		t.Fatal(err)
	}
	defer other.Close()
	tx, err := other.Begin() // the running app, in the middle of a write
	if err != nil {
		t.Fatal(err)
	}
	defer tx.Rollback()
	if _, err := tx.Exec("INSERT INTO activities (name) VALUES ('not committed yet')"); err != nil {
		t.Fatal(err)
	}
	res, err := Take(src, t.TempDir(), now)
	if err != nil {
		t.Fatal(err)
	}
	if got := testutil.Counts(t, res.Path)["activities"]; got != 2 {
		t.Fatalf("the backup holds %d activities: it must hold only what was committed (2)", got)
	}
}

func TestItWorksFromAReadOnlyFolder(t *testing.T) {
	testutil.SkipIfRoot(t)
	src := newSource(t)
	folder := filepath.Dir(src)
	if err := os.Chmod(folder, 0o500); err != nil { // like a :ro mount
		t.Fatal(err)
	}
	t.Cleanup(func() { os.Chmod(folder, 0o700) })
	if _, err := Take(src, t.TempDir(), now); err != nil {
		t.Fatal(err)
	}
}

func TestAnExistingBackupIsNeverOverwritten(t *testing.T) {
	src := newSource(t)
	dest := t.TempDir()
	existing := filepath.Join(dest, "runlog-20261122-093015.db")
	if err := os.WriteFile(existing, []byte("precious"), 0o600); err != nil {
		t.Fatal(err)
	}
	_, err := Take(src, dest, now)
	if err == nil || !strings.Contains(err.Error(), "already exists") {
		t.Fatalf("err = %v", err)
	}
	if data, _ := os.ReadFile(existing); string(data) != "precious" {
		t.Fatal("the existing backup was changed")
	}
}

func TestAMissingDatabaseIsReportedAndMakesNothing(t *testing.T) {
	dest := filepath.Join(t.TempDir(), "backups")
	_, err := Take(filepath.Join(t.TempDir(), "runlog.db"), dest, now)
	if err == nil || !strings.Contains(err.Error(), "init-db") {
		t.Fatalf("err = %v", err)
	}
	if _, statErr := os.Stat(dest); statErr == nil {
		t.Fatal("a destination folder was made for a backup that could not be")
	}
}

func TestAFileThatIsNotADatabaseIsRefusedAndLeavesNothing(t *testing.T) {
	notDB := filepath.Join(t.TempDir(), "runlog.db")
	if err := os.WriteFile(notDB, bytes.Repeat([]byte("this is not a database "), 400), 0o600); err != nil {
		t.Fatal(err)
	}
	dest := t.TempDir()
	if _, err := Take(notDB, dest, now); err == nil {
		t.Fatal("a file that is not a database was backed up")
	}
	if names := testutil.Names(t, dest); len(names) != 0 {
		t.Fatalf("left behind: %v", names)
	}
}

func TestACopyThatDoesNotMatchIsDeletedNotKept(t *testing.T) {
	clearHooks(t)
	src := newSource(t)
	dest := t.TempDir()
	beforeCheck = func(part string) { testutil.Exec(t, part, "DELETE FROM enrichments") }
	_, err := Take(src, dest, now)
	if err == nil || !strings.Contains(err.Error(), "does not hold the same rows") {
		t.Fatalf("err = %v", err)
	}
	if names := testutil.Names(t, dest); len(names) != 0 {
		t.Fatalf("left behind: %v", names)
	}
}

func TestADamagedCopyIsDeletedNotKept(t *testing.T) {
	clearHooks(t)
	damage := map[string]func(t *testing.T, part string){
		"garbage in the middle": func(t *testing.T, part string) {
			f, err := os.OpenFile(part, os.O_RDWR, 0)
			if err != nil {
				t.Fatal(err)
			}
			defer f.Close()
			if _, err := f.WriteAt(bytes.Repeat([]byte{0xFF}, 300), 4096); err != nil {
				t.Fatal(err)
			}
		},
		"cut short": func(t *testing.T, part string) {
			info, _ := os.Stat(part)
			if err := os.Truncate(part, info.Size()/2); err != nil {
				t.Fatal(err)
			}
		},
		"header overwritten": func(t *testing.T, part string) {
			f, err := os.OpenFile(part, os.O_RDWR, 0)
			if err != nil {
				t.Fatal(err)
			}
			defer f.Close()
			if _, err := f.WriteAt([]byte("not sqlite at all"), 0); err != nil {
				t.Fatal(err)
			}
		},
	}
	for name, do := range damage {
		t.Run(name, func(t *testing.T) {
			src := newSource(t)
			dest := t.TempDir()
			beforeCheck = func(part string) { do(t, part) }
			if _, err := Take(src, dest, now); err == nil {
				t.Fatal("a damaged copy was kept")
			}
			if names := testutil.Names(t, dest); len(names) != 0 {
				t.Fatalf("left behind: %v", names)
			}
		})
	}
}

func TestAWriteDuringTheCopyDoesNotFailTheBackup(t *testing.T) {
	clearHooks(t)
	src := newSource(t)
	afterCopy = func(int) { testutil.Exec(t, src, "INSERT INTO activities (name) VALUES ('written during the copy')") }
	res, err := Take(src, t.TempDir(), now)
	if err != nil {
		t.Fatal(err)
	}
	if res.Attempts != 1 {
		t.Fatalf("attempts = %d: a write during the copy must not cost a retry", res.Attempts)
	}
	if got := testutil.Counts(t, res.Path)["activities"]; got != 2 { // the snapshot was taken before the write
		t.Fatalf("activities = %d", got)
	}
}

func TestACopyThatMatchesNeitherCountWhileTheDatabaseChangesIsTriedAgain(t *testing.T) {
	clearHooks(t)
	noPause(t)
	src := newSource(t)
	calls := 0
	afterCopy = func(attempt int) {
		if attempt == 1 {
			testutil.Exec(t, src, "INSERT INTO activities (name) VALUES ('written during the copy')")
		}
	}
	beforeCheck = func(part string) {
		calls++
		if calls == 1 { // the first copy comes out short, while the database was changing
			testutil.Exec(t, part, "DELETE FROM enrichments")
		}
	}
	res, err := Take(src, t.TempDir(), now)
	if err != nil {
		t.Fatal(err)
	}
	if res.Attempts != 2 {
		t.Fatalf("attempts = %d, want 2", res.Attempts)
	}
	if got := testutil.Counts(t, res.Path)["enrichments"]; got != 3 {
		t.Fatalf("the retried copy holds %d enrichments", got)
	}
}

func TestADatabaseThatKeepsChangingAndNeverMatchesGivesUpCleanly(t *testing.T) {
	clearHooks(t)
	noPause(t)
	src := newSource(t)
	dest := t.TempDir()
	afterCopy = func(int) { testutil.Exec(t, src, "INSERT INTO activities (name) VALUES ('again')") }
	beforeCheck = func(part string) { testutil.Exec(t, part, "DELETE FROM enrichments") }
	_, err := Take(src, dest, now)
	if err == nil || !strings.Contains(err.Error(), "kept changing") {
		t.Fatalf("err = %v", err)
	}
	if names := testutil.Names(t, dest); len(names) != 0 {
		t.Fatalf("left behind: %v", names)
	}
}

func TestAFolderItMakesIsPrivateAnExistingOneIsLeftAloneAndTheFileIsPrivate(t *testing.T) {
	src := newSource(t)
	parent := t.TempDir()

	made := filepath.Join(parent, "new", "backups")
	res, err := Take(src, made, now)
	if err != nil {
		t.Fatal(err)
	}
	if mode := testutil.Mode(t, made); mode != 0o700 {
		t.Errorf("a folder it made is %o", mode)
	}
	if mode := testutil.Mode(t, res.Path); mode != 0o600 {
		t.Errorf("the backup is %o", mode)
	}

	existing := filepath.Join(parent, "existing")
	if err := os.Mkdir(existing, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(existing, 0o755); err != nil { // the owner's choice, whatever the umask said
		t.Fatal(err)
	}
	if _, err := Take(src, existing, now); err != nil {
		t.Fatal(err)
	}
	if mode := testutil.Mode(t, existing); mode != 0o755 {
		t.Errorf("an existing folder was changed to %o", mode)
	}
}

func TestEveryCopyIsWholeWhileAnotherProcessKeepsWriting(t *testing.T) {
	src := newSource(t)
	testutil.Exec(t, src, "CREATE TABLE pair_a (id INTEGER PRIMARY KEY)")
	testutil.Exec(t, src, "CREATE TABLE pair_b (id INTEGER PRIMARY KEY)")

	writer, err := sqldb.Open(src, sqldb.ReadWrite)
	if err != nil {
		t.Fatal(err)
	}
	defer writer.Close() // registered first, so it runs last: after the writer goroutine has stopped

	// stopWriter ends the writer goroutine and waits for it. It runs on every way out of the test,
	// a t.Fatal included, and before writer.Close above: a goroutine left running when its database
	// is closed fails every Begin, never looks at stop, and spins at full speed until the test
	// binary exits. It can be called twice; the test also calls it before it reads commits.
	stop := make(chan struct{})
	var wg sync.WaitGroup
	var once sync.Once
	stopWriter := func() { once.Do(func() { close(stop); wg.Wait() }) }
	defer stopWriter()
	var commits int
	wg.Add(1)
	go func() {
		defer wg.Done()
		for {
			select {
			case <-stop:
				return
			default:
			}
			tx, err := writer.Begin()
			if err != nil {
				continue
			}
			_, e1 := tx.Exec("INSERT INTO pair_a DEFAULT VALUES")
			_, e2 := tx.Exec("INSERT INTO pair_b DEFAULT VALUES")
			if e1 != nil || e2 != nil || tx.Commit() != nil {
				tx.Rollback()
				continue
			}
			commits++
		}
	}()

	dest := t.TempDir()
	made := 0
	for i := 0; i < 15; i++ {
		res, err := Take(src, dest, now.Add(time.Duration(i)*time.Second))
		if err != nil {
			t.Logf("copy %d: %v", i, err) // giving up under a flood of writes is allowed; a torn copy is not
			continue
		}
		made++
		counts := testutil.Counts(t, res.Path)
		if counts["pair_a"] != counts["pair_b"] {
			t.Fatalf("a torn snapshot: pair_a=%d pair_b=%d", counts["pair_a"], counts["pair_b"])
		}
	}
	stopWriter() // before commits is read: wg.Wait is what makes the goroutine's count safe to read
	if made < 10 {
		t.Fatalf("only %d of 15 backups were made while the writer ran (%d commits)", made, commits)
	}
	if commits == 0 {
		t.Fatal("the writer never committed, so this proved nothing")
	}
}

// ---------------------------------------------------------------- a crash that left a journal

func TestADatabaseWithAHotJournalIsBackedUpFromARepairedTemporaryCopy(t *testing.T) {
	crashed, committed := testutil.CrashedDB(t)

	// The precondition: this really is the state that stops a read-only reader.
	probe, err := sqldb.Open(crashed, sqldb.ReadOnly)
	if err != nil {
		t.Fatal(err)
	}
	_, probeErr := sqldb.Counts(probe)
	probe.Close()
	if !sqldb.IsReadOnly(probeErr) {
		t.Fatalf("a read-only reader was not stopped by the journal: %v", probeErr)
	}

	dbBefore, _ := os.ReadFile(crashed)
	journalBefore, _ := os.ReadFile(crashed + "-journal")
	dest := t.TempDir()
	res, err := Take(crashed, dest, now)
	if err != nil {
		t.Fatal(err)
	}
	if !res.Recovered {
		t.Fatal("the backup was not reported as recovered")
	}
	// The killed transaction's rows are not in it; everything committed before is.
	if got := testutil.Counts(t, res.Path); fmt.Sprint(got) != fmt.Sprint(committed) {
		t.Fatalf("the backup holds %v, want the committed %v", got, committed)
	}
	if notes := testutil.Notes(t, res.Path); fmt.Sprint(notes) != "[felt strong tired]" {
		t.Fatalf("notes = %v", notes)
	}
	// The original and its journal are exactly as the crash left them.
	dbAfter, _ := os.ReadFile(crashed)
	journalAfter, err := os.ReadFile(crashed + "-journal")
	if err != nil || !bytes.Equal(dbBefore, dbAfter) || !bytes.Equal(journalBefore, journalAfter) {
		t.Fatal("the original database or its journal was changed")
	}
	if names := testutil.Names(t, dest); len(names) != 1 {
		t.Fatalf("destination holds %v", names)
	}
}

func TestAReadOnlyRefusalWithNoJournalIsAnErrorNotARecovery(t *testing.T) {
	_, err := recoverCopy(filepath.Join(t.TempDir(), "runlog.db"), filepath.Join(t.TempDir(), "x.part"), fmt.Errorf("the original refusal"))
	if err == nil || !strings.Contains(err.Error(), "the original refusal") {
		t.Fatalf("err = %v", err)
	}
}

// "Is there a backup of that name?" is a guard: if it is yes, nothing is written. When the system
// cannot say (a permissions fault, a disk or share that is misbehaving), "no" would be a guess, and
// the rename that finishes a backup replaces whatever is there. So it refuses, and says why.
func TestABackupNameThatCannotBeLookedForIsRefusedNotAssumedFree(t *testing.T) {
	testutil.SkipIfRoot(t)
	src := newSource(t)
	dest := t.TempDir()
	if err := os.Chmod(dest, 0o000); err != nil { // nothing inside can be looked at
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chmod(dest, 0o700) })

	_, err := Take(src, dest, now)

	if err == nil || !strings.Contains(err.Error(), "could not check whether") ||
		!strings.Contains(err.Error(), "permission denied") || !strings.Contains(err.Error(), "no backup was made") {
		t.Fatalf("err = %v", err)
	}
	_ = os.Chmod(dest, 0o700)
	if names := testutil.Names(t, dest); len(names) != 0 {
		t.Fatalf("something was written: %v", names)
	}
}
