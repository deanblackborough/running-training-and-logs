package runner

import (
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"

	"github.com/deanblackborough/running-training-and-logs/backup/internal/restore"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/retention"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/status"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/store"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/testutil"
)

var now = time.Date(2026, 12, 15, 6, 30, 0, 0, time.UTC)
var raw0 = time.Date(2026, 11, 1, 8, 0, 0, 0, time.UTC)

// aDataFolder makes a data folder with a database and five raw files.
func aDataFolder(t *testing.T) string {
	t.Helper()
	data := filepath.Join(t.TempDir(), "data")
	testutil.NewDB(t, filepath.Join(data, "runlog.db"))
	for i, rel := range []string{"activities/1.json", "activities/2.json", "fit/1.fit", "fit/2.fit", "profile.json"} {
		testutil.WriteFile(t, filepath.Join(data, "raw", rel), "content of "+rel, raw0.Add(time.Duration(i)*time.Minute))
	}
	return data
}

func config(data string, dests ...string) Config {
	return Config{DataDir: data, Dests: dests, Policy: retention.Default, Now: func() time.Time { return now }}
}

// seed puts made-up older backups in a destination, one a day going back from the day before
// `now`, each a copy of the database file at path.
func seed(t *testing.T, dest, from string, n int) {
	t.Helper()
	if err := os.MkdirAll(dest, 0o700); err != nil {
		t.Fatal(err)
	}
	data, err := os.ReadFile(from)
	if err != nil {
		t.Fatal(err)
	}
	for i := 1; i <= n; i++ {
		name := store.Name(now.AddDate(0, 0, -i))
		if err := os.WriteFile(filepath.Join(dest, name), data, 0o600); err != nil {
			t.Fatal(err)
		}
	}
}

func list(t *testing.T, dest string) []string {
	t.Helper()
	all, err := store.List(dest)
	if err != nil {
		t.Fatal(err)
	}
	var names []string
	for _, b := range all {
		names = append(names, b.Name)
	}
	return names
}

func TestARunBacksUpTheDatabaseAndTheRawFilesAndWritesTheStatus(t *testing.T) {
	data := aDataFolder(t)
	dest := filepath.Join(t.TempDir(), "backups")
	reports := Run(config(data, dest))
	if len(reports) != 1 || reports[0].Exit != ExitOK {
		t.Fatalf("reports = %+v", reports)
	}
	st := reports[0].Status
	if !st.OK || st.Backup != "runlog-20261215-063000.db" || len(st.Problems) != 0 || len(st.Warnings) != 0 {
		t.Fatalf("status = %+v", st)
	}
	if !reflect.DeepEqual(st.Rows, testutil.Counts(t, filepath.Join(data, "runlog.db"))) {
		t.Fatalf("rows = %v", st.Rows)
	}
	if st.Raw == nil || st.Raw.Copied != 5 {
		t.Fatalf("raw = %+v", st.Raw)
	}
	onDisk, err := status.Read(dest)
	if err != nil || !onDisk.OK || onDisk.Backup != st.Backup {
		t.Fatalf("status.json = %+v, %v", onDisk, err)
	}
	if !reflect.DeepEqual(testutil.Tree(t, filepath.Join(dest, "raw")), testutil.Tree(t, filepath.Join(data, "raw"))) {
		t.Fatal("the raw files differ")
	}
}

func TestEachDestinationIsIndependent(t *testing.T) {
	data := aDataFolder(t)
	good := filepath.Join(t.TempDir(), "backups")
	notAFolder := filepath.Join(t.TempDir(), "a-file")
	if err := os.WriteFile(notAFolder, []byte("x"), 0o600); err != nil {
		t.Fatal(err)
	}
	reports := Run(config(data, notAFolder, good)) // the broken one is first
	if reports[0].Exit != ExitFailed || reports[1].Exit != ExitOK {
		t.Fatalf("exits = %d, %d", reports[0].Exit, reports[1].Exit)
	}
	if len(list(t, good)) != 1 {
		t.Fatal("the good destination got no backup because another failed")
	}
	if WorstExit(reports) != ExitFailed {
		t.Fatalf("WorstExit = %d", WorstExit(reports))
	}
}

func TestAMissingDatabaseIsAProblemThatIsStillRecorded(t *testing.T) {
	data := aDataFolder(t)
	if err := os.Remove(filepath.Join(data, "runlog.db")); err != nil {
		t.Fatal(err)
	}
	dest := filepath.Join(t.TempDir(), "backups")
	seed(t, dest, filepath.Join(aDataFolder(t), "runlog.db"), 5)
	reports := Run(config(data, dest))
	if reports[0].Exit != ExitFailed || reports[0].Status.OK {
		t.Fatalf("report = %+v", reports[0])
	}
	if len(reports[0].Status.Problems) != 1 || !strings.Contains(reports[0].Status.Problems[0], "init-db") {
		t.Fatalf("problems = %v", reports[0].Status.Problems)
	}
	onDisk, err := status.Read(dest)
	if err != nil || onDisk.OK || len(onDisk.Problems) != 1 {
		t.Fatalf("status.json = %+v, %v", onDisk, err)
	}
	if len(list(t, dest)) != 5 {
		t.Fatalf("a failed run pruned: %v", list(t, dest))
	}
	if onDisk.Raw == nil || onDisk.Raw.Copied != 5 {
		t.Fatalf("the raw files are independent of the database, so they are still copied: %+v", onDisk.Raw)
	}
}

func TestADestinationInsideTheRawFilesOrHoldingThemIsRefused(t *testing.T) {
	data := aDataFolder(t)
	for name, dest := range map[string]string{
		"inside raw":         filepath.Join(data, "raw", "backups"),
		"holding raw (data)": data,
		"raw itself":         filepath.Join(data, "raw"),
		"inside raw, deeper": filepath.Join(data, "raw", "fit", "x"),
	} {
		t.Run(name, func(t *testing.T) {
			reports := Run(config(data, dest))
			if reports[0].Exit != ExitFailed || !strings.Contains(strings.Join(reports[0].Status.Problems, " "), "somewhere else") {
				t.Fatalf("report = %+v", reports[0])
			}
		})
	}
	t.Run("a folder inside data but not inside raw is fine", func(t *testing.T) {
		reports := Run(config(data, filepath.Join(data, "backups")))
		if reports[0].Exit != ExitOK {
			t.Fatalf("report = %+v", reports[0])
		}
	})
}

func TestARelativeLinkToRawIsStillRefused(t *testing.T) {
	data := aDataFolder(t)
	link := filepath.Join(t.TempDir(), "looks-elsewhere")
	if err := os.Symlink(filepath.Join(data, "raw"), link); err != nil {
		t.Fatal(err)
	}
	reports := Run(config(data, link))
	if reports[0].Exit != ExitFailed {
		t.Fatalf("report = %+v", reports[0])
	}
}

func TestOldBackupsArePrunedByThePolicyAndNothingElseIsTouched(t *testing.T) {
	data := aDataFolder(t)
	dest := filepath.Join(t.TempDir(), "backups")
	seed(t, dest, filepath.Join(data, "runlog.db"), 20)
	for name, content := range map[string]string{"notes.txt": "mine", "runlog-20260101-000000.db.bak": "mine"} {
		if err := os.WriteFile(filepath.Join(dest, name), []byte(content), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	cfg := config(data, dest)
	cfg.Policy = retention.Policy{Daily: 3}
	reports := Run(cfg)
	if reports[0].Exit != ExitOK {
		t.Fatalf("report = %+v", reports[0])
	}
	want := []string{"runlog-20261215-063000.db", "runlog-20261214-063000.db", "runlog-20261213-063000.db"}
	if got := list(t, dest); !reflect.DeepEqual(got, want) {
		t.Fatalf("kept %v, want %v", got, want)
	}
	for _, name := range []string{"notes.txt", "runlog-20260101-000000.db.bak", "raw", "status.json"} {
		if _, err := os.Stat(filepath.Join(dest, name)); err != nil {
			t.Errorf("%s was touched: %v", name, err)
		}
	}
}

func TestADataShrinkMakesTheBackupWarnsAndHoldsThePruning(t *testing.T) {
	data := aDataFolder(t)
	db := filepath.Join(data, "runlog.db")
	for i := 0; i < 100; i++ {
		testutil.Exec(t, db, "INSERT INTO zzz_added_by_a_later_migration (x) VALUES (?)", i)
	}
	dest := filepath.Join(t.TempDir(), "backups")
	seed(t, dest, db, 10)                                                                    // yesterday's backups hold the 104 rows
	testutil.Exec(t, db, "DELETE FROM zzz_added_by_a_later_migration WHERE x >= 0 OR x < 4") // a bug wipes it

	cfg := config(data, dest)
	cfg.Policy = retention.Policy{Daily: 2}
	reports := Run(cfg)
	r := reports[0]
	if r.Exit != ExitWarnings || !r.Status.OK {
		t.Fatalf("exit %d, ok %v, %+v", r.Exit, r.Status.OK, r.Status)
	}
	if len(r.Status.Warnings) != 1 || !strings.Contains(r.Status.Warnings[0], "zzz_added_by_a_later_migration 104 → 0") ||
		!strings.Contains(r.Status.Warnings[0], "nothing was pruned") {
		t.Fatalf("warnings = %v", r.Status.Warnings)
	}
	if got := list(t, dest); len(got) != 11 { // the 10 from before, and the new one
		t.Fatalf("%d backups kept: the pruning was not held", len(got))
	}
	// The next run compares with the shrunken backup, so it prunes again.
	now2 := now.Add(24 * time.Hour)
	cfg.Now = func() time.Time { return now2 }
	again := Run(cfg)[0]
	if again.Exit != ExitOK || len(list(t, dest)) != 2 {
		t.Fatalf("exit %d, %d backups", again.Exit, len(list(t, dest)))
	}
}

func TestAnOrdinaryChangeIsNotAShrink(t *testing.T) {
	data := aDataFolder(t)
	db := filepath.Join(data, "runlog.db")
	dest := filepath.Join(t.TempDir(), "backups")
	seed(t, dest, db, 3)
	testutil.Exec(t, db, "DELETE FROM enrichments WHERE id = 1") // 3 rows to 2: under the floor
	if r := Run(config(data, dest))[0]; r.Exit != ExitOK {
		t.Fatalf("exit %d: %+v", r.Exit, r.Status)
	}
}

func TestAPreviousBackupThatCannotBeReadIsAWarningAndPruningCarriesOn(t *testing.T) {
	data := aDataFolder(t)
	dest := filepath.Join(t.TempDir(), "backups")
	seed(t, dest, filepath.Join(data, "runlog.db"), 5)
	newest := filepath.Join(dest, store.Name(now.AddDate(0, 0, -1)))
	if err := os.WriteFile(newest, []byte(strings.Repeat("not a database ", 500)), 0o600); err != nil {
		t.Fatal(err)
	}
	cfg := config(data, dest)
	cfg.Policy = retention.Policy{Daily: 2}
	r := Run(cfg)[0]
	if r.Exit != ExitWarnings || len(r.Status.Warnings) != 1 || !strings.Contains(r.Status.Warnings[0], "could not be read to compare with") {
		t.Fatalf("exit %d, warnings %v", r.Exit, r.Status.Warnings)
	}
	if len(list(t, dest)) != 2 {
		t.Fatalf("kept %v", list(t, dest))
	}
}

func TestABackupMadeFromARepairedCopyIsReported(t *testing.T) {
	crashed, committed := testutil.CrashedDB(t)
	data := filepath.Dir(crashed)
	dest := filepath.Join(t.TempDir(), "backups")
	r := Run(config(data, dest))[0]
	if r.Exit != ExitWarnings || !r.Status.OK {
		t.Fatalf("exit %d: %+v", r.Exit, r.Status)
	}
	if !strings.Contains(r.Status.Warnings[0], "unfinished write") {
		t.Fatalf("warnings = %v", r.Status.Warnings)
	}
	if !reflect.DeepEqual(r.Status.Rows, committed) {
		t.Fatalf("rows = %v, want the committed %v", r.Status.Rows, committed)
	}
}

func TestRawFilesThatCannotBeCopiedAreAWarningNotAFailure(t *testing.T) {
	testutil.SkipIfRoot(t)
	data := aDataFolder(t)
	dest := filepath.Join(t.TempDir(), "backups")
	Run(config(data, dest))
	testutil.WriteFile(t, filepath.Join(data, "raw", "profile.json"), "changed", raw0.Add(time.Hour))
	if err := os.Chmod(filepath.Join(dest, "raw"), 0o500); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.Chmod(filepath.Join(dest, "raw"), 0o700) })
	cfg := config(data, dest)
	cfg.Now = func() time.Time { return now.Add(time.Hour) }
	r := Run(cfg)[0]
	if r.Exit != ExitWarnings || !r.Status.OK || r.Status.Raw.Failed != 1 {
		t.Fatalf("exit %d, %+v", r.Exit, r.Status)
	}
	if !strings.Contains(r.Status.Warnings[0], "1 raw files could not be copied") {
		t.Fatalf("warnings = %v", r.Status.Warnings)
	}
}

func TestTheLastVerifyIsKeptAcrossARun(t *testing.T) {
	data := aDataFolder(t)
	dest := filepath.Join(t.TempDir(), "backups")
	Run(config(data, dest))
	if _, err := restore.Verify(dest, now.Add(time.Minute)); err != nil {
		t.Fatal(err)
	}
	cfg := config(data, dest)
	cfg.Now = func() time.Time { return now.Add(24 * time.Hour) }
	Run(cfg)
	st, err := status.Read(dest)
	if err != nil || st.Verify == nil || !st.Verify.OK {
		t.Fatalf("the verify was lost: %+v, %v", st.Verify, err)
	}
	if !st.Finished.Equal(now.Add(24 * time.Hour)) {
		t.Fatalf("finished = %v", st.Finished)
	}
}

func TestTwoRunsInTheSameSecondDoNotOverwriteEachOther(t *testing.T) {
	data := aDataFolder(t)
	dest := filepath.Join(t.TempDir(), "backups")
	Run(config(data, dest))
	first, _ := os.ReadFile(filepath.Join(dest, "runlog-20261215-063000.db"))
	r := Run(config(data, dest))[0]
	if r.Exit != ExitFailed || !strings.Contains(strings.Join(r.Status.Problems, " "), "already exists") {
		t.Fatalf("report = %+v", r)
	}
	if after, _ := os.ReadFile(filepath.Join(dest, "runlog-20261215-063000.db")); string(after) != string(first) {
		t.Fatal("the first backup was overwritten")
	}
	if len(list(t, dest)) != 1 {
		t.Fatalf("backups: %v", list(t, dest))
	}
}

func TestWorstExit(t *testing.T) {
	cases := []struct {
		exits []int
		want  int
	}{
		{nil, ExitOK},
		{[]int{ExitOK, ExitOK}, ExitOK},
		{[]int{ExitOK, ExitWarnings}, ExitWarnings},
		{[]int{ExitWarnings, ExitFailed, ExitOK}, ExitFailed},
	}
	for _, c := range cases {
		var reports []Report
		for _, e := range c.exits {
			reports = append(reports, Report{Exit: e})
		}
		if got := WorstExit(reports); got != c.want {
			t.Errorf("WorstExit(%v) = %d, want %d", c.exits, got, c.want)
		}
	}
}

func TestAFullRoundTripThroughADestinationGivesTheSameNotesAndRawFiles(t *testing.T) {
	data := aDataFolder(t)
	dest := filepath.Join(t.TempDir(), "backups")
	if r := Run(config(data, dest))[0]; r.Exit != ExitOK {
		t.Fatalf("%+v", r)
	}
	found, err := restore.Find(dest)
	if err != nil {
		t.Fatal(err)
	}
	fresh := filepath.Join(t.TempDir(), "new-computer", "data")
	got, err := restore.Restore(found.Backup, fresh, found.Raw)
	if err != nil {
		t.Fatal(err)
	}
	if notes := testutil.Notes(t, got.Database); fmt.Sprint(notes) != "[felt strong tired]" {
		t.Fatalf("notes = %v", notes)
	}
	if !reflect.DeepEqual(testutil.Counts(t, got.Database), testutil.Counts(t, filepath.Join(data, "runlog.db"))) {
		t.Fatal("the restored database differs")
	}
	if !reflect.DeepEqual(testutil.Tree(t, filepath.Join(fresh, "raw")), testutil.Tree(t, filepath.Join(data, "raw"))) {
		t.Fatal("the restored raw files differ")
	}
}

// Run is the only way to delete a backup, so it is Run that refuses a policy that could delete
// them all, whoever calls it and whatever checked the settings before. The first of these is the
// easy accident: a Config whose Policy was never filled in.
func TestAPolicyThatCouldDeleteEveryBackupIsRefusedAndNothingIsDeleted(t *testing.T) {
	for name, policy := range map[string]retention.Policy{
		"no policy at all":      {},
		"no daily backups":      {Daily: 0, Weekly: 8, Monthly: 12},
		"a negative daily":      {Daily: -1},
		"a negative weekly":     {Daily: 1, Weekly: -1},
		"a negative monthly":    {Daily: 1, Monthly: -1},
		"no daily, many others": {Daily: 0, Weekly: 520, Monthly: 240},
	} {
		t.Run(name, func(t *testing.T) {
			data := aDataFolder(t)
			first, second := filepath.Join(t.TempDir(), "a"), filepath.Join(t.TempDir(), "b")
			seed(t, first, filepath.Join(data, "runlog.db"), 5)
			seed(t, second, filepath.Join(data, "runlog.db"), 3)
			beforeFirst, beforeSecond := list(t, first), list(t, second)
			cfg := config(data, first, second)
			cfg.Policy = policy

			reports := Run(cfg)

			if len(reports) != 2 {
				t.Fatalf("reports = %+v", reports)
			}
			for _, r := range reports {
				if r.Exit != ExitFailed || r.Status.OK || len(r.Status.Problems) != 1 ||
					!strings.Contains(r.Status.Problems[0], "retention policy") ||
					!strings.Contains(r.Status.Problems[0], policy.Validate().Error()) {
					t.Fatalf("%s: report = %+v", r.Dest, r)
				}
				if r.Status.Backup != "" {
					t.Errorf("%s: a backup was made with a policy that was not safe: %s", r.Dest, r.Status.Backup)
				}
				if saved, err := status.Read(r.Dest); err != nil || saved.OK || len(saved.Problems) != 1 {
					t.Errorf("%s: the destination's status.json should say the run failed: %+v, %v", r.Dest, saved, err)
				}
				if _, err := os.Stat(filepath.Join(r.Dest, "raw")); err == nil {
					t.Errorf("%s: raw files were copied by a run that was refused", r.Dest)
				}
			}
			if got := list(t, first); !reflect.DeepEqual(got, beforeFirst) {
				t.Errorf("first destination: had %v, now %v", beforeFirst, got)
			}
			if got := list(t, second); !reflect.DeepEqual(got, beforeSecond) {
				t.Errorf("second destination: had %v, now %v", beforeSecond, got)
			}
		})
	}
}

// The check in Run refuses early. The one next to the deletion is the one that cannot be bypassed
// by a later change to Run.
func TestPruneItselfRefusesAPolicyThatCouldDeleteEverything(t *testing.T) {
	data := aDataFolder(t)
	dest := filepath.Join(t.TempDir(), "backups")
	seed(t, dest, filepath.Join(data, "runlog.db"), 5)
	before := list(t, dest)

	problems := prune(dest, retention.Policy{})

	if len(problems) != 1 || !strings.Contains(problems[0], "not pruned") {
		t.Fatalf("problems = %v", problems)
	}
	if got := list(t, dest); !reflect.DeepEqual(got, before) {
		t.Fatalf("had %v, now %v", before, got)
	}
}
