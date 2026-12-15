package main

import (
	"bytes"
	"context"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/deanblackborough/running-training-and-logs/backup/internal/status"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/store"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/testutil"
)

var clock = time.Date(2026, 12, 15, 6, 30, 0, 0, time.UTC)

// runAsProgram makes the test binary run the real main() and nothing else, which is how the tests
// that send the program real signals start it (signals_test.go).
const runAsProgram = "RUNLOG_BACKUP_TEST_RUN_MAIN"

func TestMain(m *testing.M) {
	if os.Getenv(runAsProgram) != "" {
		main() // exits
		return
	}
	os.Exit(m.Run())
}

type result struct {
	code        int
	out, errOut string
}

// do runs the command line with the given environment and clock.
func do(t *testing.T, env map[string]string, now time.Time, args ...string) result {
	t.Helper()
	var out, errOut bytes.Buffer
	a := &app{
		stdout: &out,
		stderr: &errOut,
		getenv: func(k string) string { return env[k] },
		now:    func() time.Time { return now },
	}
	return result{a.run(args), out.String(), errOut.String()}
}

// aDataFolder makes data/ with a database and a few raw files.
func aDataFolder(t *testing.T) string {
	t.Helper()
	data := filepath.Join(t.TempDir(), "data")
	testutil.NewDB(t, filepath.Join(data, "runlog.db"))
	for i, rel := range []string{"activities/1.json", "fit/1.fit", "profile.json"} {
		testutil.WriteFile(t, filepath.Join(data, "raw", rel), "content of "+rel, time.Date(2026, 11, 1, 8, i, 0, 0, time.UTC))
	}
	return data
}

func TestNoCommandOrAnUnknownOneIsAUsageError(t *testing.T) {
	if r := do(t, nil, clock); r.code != 2 || !strings.Contains(r.errOut, "Usage:") {
		t.Fatalf("no command: %+v", r)
	}
	if r := do(t, nil, clock, "frobnicate"); r.code != 2 || !strings.Contains(r.errOut, `unknown command "frobnicate"`) {
		t.Fatalf("unknown command: %+v", r)
	}
	if r := do(t, nil, clock, "help"); r.code != 0 || !strings.Contains(r.out, "Exit codes") {
		t.Fatalf("help: %+v", r)
	}
	if r := do(t, nil, clock, "run", "--nonsense"); r.code != 2 {
		t.Fatalf("a flag that does not exist: %+v", r)
	}
	if r := do(t, nil, clock, "run", "extra"); r.code != 2 || !strings.Contains(r.errOut, "unexpected argument") {
		t.Fatalf("a stray argument: %+v", r)
	}
}

func TestRunBacksUpAndSaysWhatItDid(t *testing.T) {
	data := aDataFolder(t)
	dest := filepath.Join(t.TempDir(), "backups")
	r := do(t, nil, clock, "run", "--data", data, "--to", dest)
	if r.code != 0 || r.errOut != "" {
		t.Fatalf("%+v", r)
	}
	for _, want := range []string{
		"Backed up the database to " + dest + "/runlog-20261215-063000.db (3 tables, 9 rows)",
		"Raw files in " + dest + "/raw: 3 copied, 0 already there",
	} {
		if !strings.Contains(r.out, want) {
			t.Errorf("output lacks %q:\n%s", want, r.out)
		}
	}
	// Again, the next day: the raw files are already there.
	r = do(t, nil, clock.Add(24*time.Hour), "run", "--data", data, "--to", dest)
	if r.code != 0 || !strings.Contains(r.out, "0 copied, 3 already there") {
		t.Fatalf("%+v", r)
	}
}

func TestSettingsComeFromTheEnvironmentAndOptionsOverrideThem(t *testing.T) {
	data := aDataFolder(t)
	fromEnv := filepath.Join(t.TempDir(), "from-env")
	fromFlag := filepath.Join(t.TempDir(), "from-flag")
	env := map[string]string{"RUNLOG_DATA_DIR": data, "RUNLOG_BACKUPS_DIR": fromEnv}
	if r := do(t, env, clock, "run"); r.code != 0 {
		t.Fatalf("%+v", r)
	}
	if got := fmt.Sprint(len(mustList(t, fromEnv))); got != "1" {
		t.Fatalf("the environment's folder holds %s backups", got)
	}
	if r := do(t, env, clock.Add(time.Hour), "run", "--to", fromFlag); r.code != 0 {
		t.Fatalf("%+v", r)
	}
	if len(mustList(t, fromFlag)) != 1 || len(mustList(t, fromEnv)) != 1 {
		t.Fatal("an option did not replace the environment's destination")
	}
}

func mustStatus(t *testing.T, dir string) status.Status {
	t.Helper()
	st, err := status.Read(dir)
	if err != nil {
		t.Fatal(err)
	}
	return st
}

func mustList(t *testing.T, dir string) []store.Backup {
	t.Helper()
	all, err := store.List(dir)
	if err != nil {
		t.Fatal(err)
	}
	return all
}

func TestNoDestinationIsAUsageError(t *testing.T) {
	r := do(t, map[string]string{"RUNLOG_DATA_DIR": aDataFolder(t)}, clock, "run")
	if r.code != 2 || !strings.Contains(r.errOut, "no destination") {
		t.Fatalf("%+v", r)
	}
}

func TestABadSettingNamesItsOwnVariableAndExitsTwo(t *testing.T) {
	data, dest := aDataFolder(t), filepath.Join(t.TempDir(), "b")
	for _, c := range []struct{ name, value, want string }{
		{"RUNLOG_BACKUP_KEEP", "0", "RUNLOG_BACKUP_KEEP must be a whole number from 1 to 365"},
		{"RUNLOG_BACKUP_KEEP", "366", "RUNLOG_BACKUP_KEEP must be a whole number from 1 to 365"},
		{"RUNLOG_BACKUP_KEEP", "abc", "RUNLOG_BACKUP_KEEP must be a whole number from 1 to 365"},
		{"RUNLOG_BACKUP_KEEP", "1.5", "RUNLOG_BACKUP_KEEP must be a whole number from 1 to 365"},
		{"RUNLOG_BACKUP_KEEP", "-3", "RUNLOG_BACKUP_KEEP must be a whole number from 1 to 365"},
		{"RUNLOG_BACKUP_KEEP_WEEKLY", "521", "RUNLOG_BACKUP_KEEP_WEEKLY must be a whole number from 0 to 520"},
		{"RUNLOG_BACKUP_KEEP_MONTHLY", "x", "RUNLOG_BACKUP_KEEP_MONTHLY must be a whole number from 0 to 240"},
	} {
		env := map[string]string{"RUNLOG_DATA_DIR": data, "RUNLOG_BACKUPS_DIR": dest, c.name: c.value}
		r := do(t, env, clock, "run")
		if r.code != 2 || !strings.Contains(r.errOut, c.want) {
			t.Errorf("%s=%q: %+v", c.name, c.value, r)
		}
	}
	if _, err := os.Stat(dest); err == nil {
		t.Error("a bad setting still made a backup")
	}
	// Blank means "not set", as it does in the app.
	env := map[string]string{"RUNLOG_DATA_DIR": data, "RUNLOG_BACKUPS_DIR": dest, "RUNLOG_BACKUP_KEEP": " "}
	if r := do(t, env, clock, "run"); r.code != 0 {
		t.Errorf("a blank setting: %+v", r)
	}
	// And a bad option, not just a bad variable.
	if r := do(t, nil, clock, "run", "--data", data, "--to", dest, "--keep-daily", "0"); r.code != 2 {
		t.Errorf("--keep-daily 0: %+v", r)
	}
}

func TestTheRetentionSettingsDecideWhatIsKept(t *testing.T) {
	data := aDataFolder(t)
	dest := filepath.Join(t.TempDir(), "backups")
	for i := 0; i < 5; i++ {
		r := do(t, map[string]string{"RUNLOG_BACKUP_KEEP": "2", "RUNLOG_BACKUP_KEEP_WEEKLY": "0", "RUNLOG_BACKUP_KEEP_MONTHLY": "0"},
			clock.Add(time.Duration(i)*24*time.Hour), "run", "--data", data, "--to", dest)
		if r.code != 0 {
			t.Fatalf("run %d: %+v", i, r)
		}
	}
	if got := mustList(t, dest); len(got) != 2 {
		t.Fatalf("kept %d, want 2", len(got))
	}
}

func TestAMissingDatabaseFailsWithExitOneAndSaysWhy(t *testing.T) {
	r := do(t, nil, clock, "run", "--data", t.TempDir(), "--to", filepath.Join(t.TempDir(), "b"))
	if r.code != 1 || !strings.Contains(r.errOut, "Backup failed:") || !strings.Contains(r.errOut, "init-db") {
		t.Fatalf("%+v", r)
	}
}

func TestADataShrinkExitsThreeWithAWarning(t *testing.T) {
	data := aDataFolder(t)
	db := filepath.Join(data, "runlog.db")
	for i := 0; i < 100; i++ {
		testutil.Exec(t, db, "INSERT INTO zzz_added_by_a_later_migration (x) VALUES (?)", i)
	}
	dest := filepath.Join(t.TempDir(), "backups")
	if r := do(t, nil, clock, "run", "--data", data, "--to", dest); r.code != 0 {
		t.Fatalf("%+v", r)
	}
	testutil.Exec(t, db, "DELETE FROM zzz_added_by_a_later_migration")
	r := do(t, nil, clock.Add(24*time.Hour), "run", "--data", data, "--to", dest)
	if r.code != 3 || !strings.Contains(r.errOut, "Warning: The data shrank") || !strings.Contains(r.out, "Backed up the database") {
		t.Fatalf("%+v", r)
	}
}

func TestOneBadDestinationFailsTheRunButNotTheOtherDestination(t *testing.T) {
	data := aDataFolder(t)
	notAFolder := filepath.Join(t.TempDir(), "file")
	if err := os.WriteFile(notAFolder, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	good := filepath.Join(t.TempDir(), "good")
	r := do(t, nil, clock, "run", "--data", data, "--to", notAFolder, "--to", good)
	if r.code != 1 || len(mustList(t, good)) != 1 {
		t.Fatalf("%+v", r)
	}
}

// ---------------------------------------------------------------- restore

func TestRestoreFillsAnEmptyFolderFromADestinationAndTellsYouWhatNext(t *testing.T) {
	data := aDataFolder(t)
	dest := filepath.Join(t.TempDir(), "backups")
	do(t, nil, clock, "run", "--data", data, "--to", dest)
	fresh := filepath.Join(t.TempDir(), "new", "data")
	r := do(t, nil, clock, "restore", "--from", dest, "--to", fresh)
	if r.code != 0 {
		t.Fatalf("%+v", r)
	}
	for _, want := range []string{
		"Restored runlog-20261215-063000.db to " + fresh + "/runlog.db",
		"3 tables, 9 rows",
		"activities                       2",
		"zzz_added_by_a_later_migration   4",
		"Raw files: 3 copied, 0 already there.",
		"runlog init-db",
	} {
		if !strings.Contains(r.out, want) {
			t.Errorf("output lacks %q:\n%s", want, r.out)
		}
	}
	if got := testutil.Counts(t, filepath.Join(fresh, "runlog.db")); got["activities"] != 2 {
		t.Fatalf("restored %v", got)
	}
	if len(testutil.Tree(t, filepath.Join(fresh, "raw"))) != 3 {
		t.Fatal("the raw files did not come back")
	}
}

func TestRestoreTakesAFileSaysRawWasNotRestoredAndCanBeGivenTheRawFolder(t *testing.T) {
	data := aDataFolder(t)
	dest := filepath.Join(t.TempDir(), "backups")
	do(t, nil, clock, "run", "--data", data, "--to", dest)
	file := filepath.Join(dest, "runlog-20261215-063000.db")

	one := filepath.Join(t.TempDir(), "one")
	r := do(t, nil, clock, "restore", "--from", file, "--to", one)
	if r.code != 0 || !strings.Contains(r.out, "No raw files were restored") || !strings.Contains(r.out, "runlog backfill") {
		t.Fatalf("%+v", r)
	}
	two := filepath.Join(t.TempDir(), "two")
	r = do(t, nil, clock, "restore", "--from", file, "--to", two, "--raw-from", filepath.Join(dest, "raw"))
	if r.code != 0 || !strings.Contains(r.out, "Raw files: 3 copied") {
		t.Fatalf("%+v", r)
	}
}

func TestRestoreUsesRunlogDataDirWhenNoTargetIsGiven(t *testing.T) {
	data := aDataFolder(t)
	dest := filepath.Join(t.TempDir(), "backups")
	do(t, nil, clock, "run", "--data", data, "--to", dest)
	fresh := filepath.Join(t.TempDir(), "from-env")
	r := do(t, map[string]string{"RUNLOG_DATA_DIR": fresh}, clock, "restore", "--from", dest)
	if r.code != 0 {
		t.Fatalf("%+v", r)
	}
	if _, err := os.Stat(filepath.Join(fresh, "runlog.db")); err != nil {
		t.Fatal(err)
	}
}

func TestRestoreRefusesToReplaceADatabaseAndSaysHow(t *testing.T) {
	data := aDataFolder(t)
	dest := filepath.Join(t.TempDir(), "backups")
	do(t, nil, clock, "run", "--data", data, "--to", dest)
	before, _ := os.ReadFile(filepath.Join(data, "runlog.db"))
	r := do(t, nil, clock, "restore", "--from", dest, "--to", data)
	if r.code != 1 || !strings.Contains(r.errOut, "Restore failed: There is already a database at") ||
		!strings.Contains(r.errOut, "move that file aside") {
		t.Fatalf("%+v", r)
	}
	if after, _ := os.ReadFile(filepath.Join(data, "runlog.db")); !bytes.Equal(before, after) {
		t.Fatal("the database was changed")
	}
}

func TestRestoreReportsWhatItCannotFind(t *testing.T) {
	r := do(t, nil, clock, "restore", "--from", filepath.Join(t.TempDir(), "nowhere"), "--to", t.TempDir())
	if r.code != 1 || !strings.Contains(r.errOut, "Restore failed: There is no backup at") {
		t.Fatalf("a place that is not there: %+v", r)
	}
	r = do(t, nil, clock, "restore", "--from", t.TempDir(), "--to", t.TempDir())
	if r.code != 1 || !strings.Contains(r.errOut, "no backup (runlog-YYYYMMDD-HHMMSS.db)") {
		t.Fatalf("an empty folder: %+v", r)
	}
	data := aDataFolder(t)
	dest := filepath.Join(t.TempDir(), "backups")
	do(t, nil, clock, "run", "--data", data, "--to", dest)
	r = do(t, nil, clock, "restore", "--from", dest, "--to", t.TempDir(), "--raw-from", filepath.Join(t.TempDir(), "no-raw"))
	if r.code != 1 || !strings.Contains(r.errOut, "There is no raw folder at") {
		t.Fatalf("a raw folder that is not there: %+v", r)
	}
}

func TestRestoreNeedsToBeToldWhereFrom(t *testing.T) {
	r := do(t, nil, clock, "restore")
	if r.code != 2 || !strings.Contains(r.errOut, "--from") {
		t.Fatalf("%+v", r)
	}
}

// ---------------------------------------------------------------- verify

func TestVerifyTriesARestoreAndSaysSo(t *testing.T) {
	data := aDataFolder(t)
	dest := filepath.Join(t.TempDir(), "backups")
	do(t, nil, clock, "run", "--data", data, "--to", dest)
	r := do(t, nil, clock.Add(time.Hour), "verify", "--from", dest)
	if r.code != 0 || !strings.Contains(r.out, "Verified runlog-20261215-063000.db") {
		t.Fatalf("%+v", r)
	}
	// By default it verifies the destination the environment names.
	r = do(t, map[string]string{"RUNLOG_BACKUPS_DIR": dest}, clock.Add(time.Hour), "verify")
	if r.code != 0 {
		t.Fatalf("%+v", r)
	}
}

func TestVerifyFailsWithExitOneOnADamagedBackup(t *testing.T) {
	data := aDataFolder(t)
	dest := filepath.Join(t.TempDir(), "backups")
	do(t, nil, clock, "run", "--data", data, "--to", dest)
	if err := os.WriteFile(filepath.Join(dest, "runlog-20261215-063000.db"), bytes.Repeat([]byte("damaged "), 2000), 0o600); err != nil {
		t.Fatal(err)
	}
	r := do(t, nil, clock, "verify", "--from", dest)
	if r.code != 1 || !strings.Contains(r.errOut, "Verify failed:") {
		t.Fatalf("%+v", r)
	}
	if r := do(t, nil, clock, "verify"); r.code != 2 {
		t.Fatalf("with nowhere to look: %+v", r)
	}
}

// ---------------------------------------------------------------- status

func TestStatusSaysWhetherBackupsAreHappening(t *testing.T) {
	data := aDataFolder(t)
	dest := filepath.Join(t.TempDir(), "backups")

	r := do(t, nil, clock, "status", "--to", dest)
	if r.code != 1 || !strings.Contains(r.out, "has not run here yet") || !strings.Contains(r.out, "there is no backup here") {
		t.Fatalf("before any run: %+v", r)
	}

	do(t, nil, clock, "run", "--data", data, "--to", dest)
	r = do(t, nil, clock.Add(5*time.Hour), "status", "--to", dest)
	if r.code != 0 || !strings.Contains(r.out, "last run: 2026-12-15 06:30 UTC, ok") || !strings.Contains(r.out, "5 hours ago") {
		t.Fatalf("after a run: %+v", r)
	}

	r = do(t, nil, clock.Add(40*time.Hour), "status", "--to", dest) // over the 36 h default
	if r.code != 1 || !strings.Contains(r.out, "older than 36h0m0s") {
		t.Fatalf("too old: %+v", r)
	}
	if r := do(t, nil, clock.Add(40*time.Hour), "status", "--to", dest, "--max-age", "72h"); r.code != 0 {
		t.Fatalf("with a longer limit: %+v", r)
	}
}

func TestStatusFailsAfterAFailedRunAndAFailedVerifyButNotAfterAWarning(t *testing.T) {
	data := aDataFolder(t)
	dest := filepath.Join(t.TempDir(), "backups")
	do(t, nil, clock, "run", "--data", data, "--to", dest)

	// A run that failed (the database has gone).
	if err := os.Remove(filepath.Join(data, "runlog.db")); err != nil {
		t.Fatal(err)
	}
	do(t, nil, clock.Add(time.Hour), "run", "--data", data, "--to", dest)
	r := do(t, nil, clock.Add(2*time.Hour), "status", "--to", dest)
	if r.code != 1 || !strings.Contains(r.out, "FAILED") || !strings.Contains(r.out, "problem:") {
		t.Fatalf("after a failed run: %+v", r)
	}

	// A run with only a warning is still healthy.
	data2 := aDataFolder(t)
	dest2 := filepath.Join(t.TempDir(), "backups")
	for i := 0; i < 100; i++ {
		testutil.Exec(t, filepath.Join(data2, "runlog.db"), "INSERT INTO zzz_added_by_a_later_migration (x) VALUES (?)", i)
	}
	do(t, nil, clock, "run", "--data", data2, "--to", dest2)
	testutil.Exec(t, filepath.Join(data2, "runlog.db"), "DELETE FROM zzz_added_by_a_later_migration")
	if r := do(t, nil, clock.Add(24*time.Hour), "run", "--data", data2, "--to", dest2); r.code != 3 {
		t.Fatalf("setting up the warning: %+v", r)
	}
	r = do(t, nil, clock.Add(25*time.Hour), "status", "--to", dest2)
	if r.code != 0 || !strings.Contains(r.out, "warning:") {
		t.Fatalf("after a warning: %+v", r)
	}

	// A verify that failed.
	if err := os.WriteFile(filepath.Join(dest2, "runlog-20261216-063000.db"), bytes.Repeat([]byte("damaged "), 2000), 0o600); err != nil {
		t.Fatal(err)
	}
	do(t, nil, clock.Add(26*time.Hour), "verify", "--from", dest2)
	r = do(t, nil, clock.Add(27*time.Hour), "status", "--to", dest2)
	if r.code != 1 || !strings.Contains(r.out, "last verify:") || !strings.Contains(r.out, "FAILED") {
		t.Fatalf("after a failed verify: %+v", r)
	}
}

// ---------------------------------------------------------------- schedule

// ticking is a clock that moves when the program sleeps, and that stops the program when its
// stop function says so, so days of schedule take milliseconds.
type ticking struct {
	now    time.Time
	start  time.Time
	stop   func(k *ticking) bool
	cancel context.CancelFunc
	sleeps int
	t      *testing.T
}

func (k *ticking) sleep(ctx context.Context, d time.Duration) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	k.sleeps++
	k.now = k.now.Add(d)
	if k.now.Sub(k.start) > 90*24*time.Hour {
		k.t.Fatal("still going after 90 simulated days: what the test waits for never happened")
	}
	if k.stop(k) {
		k.cancel()
		return ctx.Err()
	}
	return nil
}

func doSchedule(t *testing.T, env map[string]string, start time.Time, stop func(k *ticking) bool, args ...string) (result, *ticking) {
	t.Helper()
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	k := &ticking{now: start, start: start, stop: stop, cancel: cancel, t: t}
	var out, errOut bytes.Buffer
	a := &app{
		stdout: &out, stderr: &errOut,
		getenv: func(name string) string { return env[name] },
		now:    func() time.Time { return k.now },
		ctx:    ctx, sleep: k.sleep,
	}
	code := a.run(append([]string{"schedule"}, args...))
	return result{code, out.String(), errOut.String()}, k
}

func backupNames(t *testing.T, dest string) []string {
	t.Helper()
	var names []string
	for _, b := range mustList(t, dest) {
		names = append(names, b.Name)
	}
	return names
}

func TestScheduleBacksUpAtOnceChecksItAndThenBacksUpAgainTheNextMorning(t *testing.T) {
	data := aDataFolder(t)
	dest := filepath.Join(t.TempDir(), "backups")
	env := map[string]string{"RUNLOG_DATA_DIR": data, "RUNLOG_BACKUPS_DIR": dest}
	start := time.Date(2026, 12, 15, 14, 0, 0, 0, time.UTC)

	r, _ := doSchedule(t, env, start, func(*ticking) bool { return len(mustList(t, dest)) >= 2 })

	if r.code != 0 || r.errOut != "" {
		t.Fatalf("%+v", r)
	}
	want := []string{"runlog-20261216-063000.db", "runlog-20261215-140000.db"}
	if got := backupNames(t, dest); strings.Join(got, " ") != strings.Join(want, " ") {
		t.Fatalf("backups = %v, want %v", got, want)
	}
	for _, line := range []string{
		"every day at 06:30 (UTC)",
		"Backed up the database to " + dest + "/runlog-20261215-140000.db",
		"Verified runlog-20261215-140000.db: restored into a temporary folder, and it passed.",
		"Next backup: Wed 2026-12-16 06:30 UTC.",
		"Backed up the database to " + dest + "/runlog-20261216-063000.db",
	} {
		if !strings.Contains(r.out, line) {
			t.Errorf("output lacks %q:\n%s", line, r.out)
		}
	}
	if strings.Count(r.out, "Verified") != 1 {
		t.Errorf("it should verify once, then wait a week:\n%s", r.out)
	}
	st := mustStatus(t, dest)
	if !st.OK || st.Verify == nil || !st.Verify.OK {
		t.Fatalf("status.json = %+v", st)
	}
}

func TestAScheduleStartedAgainTheSameDayDoesNotBackUpAgain(t *testing.T) {
	data := aDataFolder(t)
	dest := filepath.Join(t.TempDir(), "backups")
	env := map[string]string{"RUNLOG_DATA_DIR": data, "RUNLOG_BACKUPS_DIR": dest}
	start := time.Date(2026, 12, 15, 14, 0, 0, 0, time.UTC)
	doSchedule(t, env, start, func(k *ticking) bool { return len(mustList(t, dest)) >= 1 })

	r, k := doSchedule(t, env, start.Add(2*time.Hour), func(k *ticking) bool { return k.sleeps >= 5 })

	if r.code != 0 || len(mustList(t, dest)) != 1 {
		t.Fatalf("%+v, backups %v", r, backupNames(t, dest))
	}
	if !strings.Contains(r.out, "Next backup: Wed 2026-12-16 06:30 UTC.") || k.sleeps != 5 {
		t.Fatalf("sleeps %d:\n%s", k.sleeps, r.out)
	}
}

func TestTheTimeComesFromTheEnvironmentAndAnOptionOverridesIt(t *testing.T) {
	data := aDataFolder(t)
	dest := filepath.Join(t.TempDir(), "backups")
	env := map[string]string{"RUNLOG_DATA_DIR": data, "RUNLOG_BACKUPS_DIR": dest, "RUNLOG_BACKUP_TIME": "07:15"}
	start := time.Date(2026, 12, 15, 14, 0, 0, 0, time.UTC)
	stopOnce := func(k *ticking) bool { return true }

	r, _ := doSchedule(t, env, start, stopOnce)
	if !strings.Contains(r.out, "every day at 07:15") || !strings.Contains(r.out, "Next backup: Wed 2026-12-16 07:15 UTC.") {
		t.Fatalf("from the environment:\n%s", r.out)
	}
	r, _ = doSchedule(t, env, start, stopOnce, "--at", "08:45")
	if !strings.Contains(r.out, "every day at 08:45") {
		t.Fatalf("from the option:\n%s", r.out)
	}
}

func TestABadTimeNamesWhereItCameFromAndExitsTwoBeforeDoingAnything(t *testing.T) {
	data := aDataFolder(t)
	dest := filepath.Join(t.TempDir(), "backups")
	env := map[string]string{"RUNLOG_DATA_DIR": data, "RUNLOG_BACKUPS_DIR": dest}
	never := func(*ticking) bool { t.Fatal("it should not have started"); return false }

	env["RUNLOG_BACKUP_TIME"] = "25:00"
	r, _ := doSchedule(t, env, clock, never)
	if r.code != 2 || !strings.Contains(r.errOut, `RUNLOG_BACKUP_TIME must look like 06:30, or be 'off', not "25:00"`) {
		t.Fatalf("environment: %+v", r)
	}
	delete(env, "RUNLOG_BACKUP_TIME")
	r, _ = doSchedule(t, env, clock, never, "--at", "noon")
	if r.code != 2 || !strings.Contains(r.errOut, `--at must look like 06:30`) {
		t.Fatalf("option: %+v", r)
	}
	r, _ = doSchedule(t, map[string]string{"RUNLOG_DATA_DIR": data}, clock, never)
	if r.code != 2 || !strings.Contains(r.errOut, "no destination") {
		t.Fatalf("no destination: %+v", r)
	}
	env["RUNLOG_BACKUP_KEEP"] = "0"
	r, _ = doSchedule(t, env, clock, never)
	if r.code != 2 || !strings.Contains(r.errOut, "RUNLOG_BACKUP_KEEP must be a whole number") {
		t.Fatalf("keep: %+v", r)
	}
	if _, err := os.Stat(dest); err == nil {
		t.Fatal("a refused schedule still made a backup")
	}
}

func TestScheduleOffWaitsAndBacksUpNothingUntilItIsStopped(t *testing.T) {
	data := aDataFolder(t)
	dest := filepath.Join(t.TempDir(), "backups")
	var out, errOut bytes.Buffer
	ctx, cancel := context.WithTimeout(context.Background(), 50*time.Millisecond)
	defer cancel()
	a := &app{
		stdout: &out, stderr: &errOut, ctx: ctx,
		getenv: func(name string) string {
			return map[string]string{"RUNLOG_DATA_DIR": data, "RUNLOG_BACKUPS_DIR": dest, "RUNLOG_BACKUP_TIME": "off"}[name]
		},
		now: func() time.Time { return clock },
	}
	if code := a.run([]string{"schedule"}); code != 0 {
		t.Fatalf("exit %d: %s", code, errOut.String())
	}
	if !strings.Contains(out.String(), "is off") || len(mustList(t, dest)) != 0 {
		t.Fatalf("output %q, backups %v", out.String(), backupNames(t, dest))
	}
}

func TestStatusDoesNotCheckTheAgeWhenBackingUpByItselfIsOff(t *testing.T) {
	data := aDataFolder(t)
	dest := filepath.Join(t.TempDir(), "backups")
	do(t, nil, clock, "run", "--data", data, "--to", dest)
	later := clock.Add(100 * time.Hour)

	if r := do(t, nil, later, "status", "--to", dest); r.code != 1 {
		t.Fatalf("by default an old backup fails: %+v", r)
	}
	off := map[string]string{"RUNLOG_BACKUP_TIME": "off"}
	if r := do(t, off, later, "status", "--to", dest); r.code != 0 {
		t.Fatalf("with scheduling off an old backup is what was asked for: %+v", r)
	}
	if r := do(t, off, later, "status", "--to", dest, "--max-age", "36h"); r.code != 1 {
		t.Fatalf("an explicit --max-age still applies: %+v", r)
	}
}

func TestHelpListsSchedule(t *testing.T) {
	if r := do(t, nil, clock, "help"); !strings.Contains(r.out, "schedule") || !strings.Contains(r.out, "--at HH:MM") {
		t.Fatalf("%+v", r)
	}
}

// The settings are checked twice: here, early, with the name of the flag, and by the runner, where
// the deleting happens. They must agree, or a setting that gets through here would only be refused
// later, as a failed run, instead of as a usage error at the start (and `schedule` would take it on).
func TestEverySettingTheCommandLineAcceptsIsOneTheRunnerAccepts(t *testing.T) {
	accepted, refused := 0, 0
	for _, daily := range []string{"-1", "0", "1", "14", "365", "366"} {
		for _, weekly := range []string{"-1", "0", "8", "520", "521"} {
			for _, monthly := range []string{"-1", "0", "12", "240", "241"} {
				a := &app{stderr: io.Discard, getenv: func(string) string { return "" }, now: func() time.Time { return clock }}
				flags := a.flagSet("run")
				settings, err := a.addRunSettings(flags)
				if err != nil {
					t.Fatal(err)
				}
				args := []string{"--to", t.TempDir(), "--keep-daily", daily, "--keep-weekly", weekly, "--keep-monthly", monthly}
				if err := flags.Parse(args); err != nil {
					t.Fatal(err)
				}
				cfg, err := settings.config(a)
				if err != nil {
					refused++
					continue
				}
				accepted++
				if err := cfg.Policy.Validate(); err != nil {
					t.Errorf("%v was accepted, but the runner would refuse it: %v", args[2:], err)
				}
			}
		}
	}
	if accepted == 0 || refused == 0 {
		t.Fatalf("the table tested nothing: accepted %d, refused %d", accepted, refused)
	}
}
