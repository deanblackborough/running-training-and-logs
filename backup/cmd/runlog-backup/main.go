// Command runlog-backup backs up and restores the runlog database. It is a separate program from
// the web app on purpose: it shares no code with it, talks to it only through files, and keeps
// working when the app does not. See docs/backup-service-plan.md.
package main

import (
	"errors"
	"flag"
	"fmt"
	"io"
	"io/fs"
	"os"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/deanblackborough/running-training-and-logs/backup/internal/restore"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/retention"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/runner"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/status"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/store"
)

func main() {
	setUmask()
	a := &app{stdout: os.Stdout, stderr: os.Stderr, getenv: os.Getenv, now: time.Now}
	os.Exit(a.run(os.Args[1:]))
}

// app is the command line, with everything it touches passed in so the tests can run it.
type app struct {
	stdout, stderr io.Writer
	getenv         func(string) string
	now            func() time.Time
}

const usage = `Usage: runlog-backup COMMAND [OPTIONS]

Commands:
  run       Back up the database (and a copy of raw/) into each destination, then prune.
  restore   Fill an empty data folder from a backup.
  verify    Restore the newest backup into a temporary folder and check it.
  status    Say whether backups are happening. Exits 1 if they are not.

Settings come from options, or from the environment when an option is not given:
  --data DIR           RUNLOG_DATA_DIR          the data folder (default: data)
  --to DIR             RUNLOG_BACKUPS_DIR       a destination; repeat for several
  --keep-daily N       RUNLOG_BACKUP_KEEP       daily backups to keep, 1 to 365 (default 14)
  --keep-weekly N      RUNLOG_BACKUP_KEEP_WEEKLY   weekly backups to keep, 0 to 520 (default 8)
  --keep-monthly N     RUNLOG_BACKUP_KEEP_MONTHLY  monthly backups to keep, 0 to 240 (default 12)

Exit codes: 0 fine, 1 failed, 2 wrong options or settings, 3 a backup was made but needs a look.
`

func (a *app) run(args []string) int {
	if len(args) == 0 {
		fmt.Fprint(a.stderr, usage)
		return runner.ExitUsage
	}
	switch args[0] {
	case "run":
		return a.cmdRun(args[1:])
	case "restore":
		return a.cmdRestore(args[1:])
	case "verify":
		return a.cmdVerify(args[1:])
	case "status":
		return a.cmdStatus(args[1:])
	case "help", "-h", "--help":
		fmt.Fprint(a.stdout, usage)
		return runner.ExitOK
	default:
		fmt.Fprintf(a.stderr, "runlog-backup: unknown command %q\n\n%s", args[0], usage)
		return runner.ExitUsage
	}
}

// ---------------------------------------------------------------- settings

type multiFlag []string

func (m *multiFlag) String() string     { return strings.Join(*m, ",") }
func (m *multiFlag) Set(v string) error { *m = append(*m, v); return nil }

// envInt reads a whole-number setting from the environment, naming the variable when it is wrong.
func (a *app) envInt(name string, def, lo, hi int) (int, error) {
	text := strings.TrimSpace(a.getenv(name))
	if text == "" {
		return def, nil
	}
	n, err := strconv.Atoi(text)
	if err != nil || n < lo || n > hi {
		return 0, fmt.Errorf("%s must be a whole number from %d to %d, not %q", name, lo, hi, text)
	}
	return n, nil
}

func (a *app) flagSet(name string) *flag.FlagSet {
	flags := flag.NewFlagSet("runlog-backup "+name, flag.ContinueOnError)
	flags.SetOutput(a.stderr)
	return flags
}

func (a *app) dataDefault() string {
	if v := strings.TrimSpace(a.getenv("RUNLOG_DATA_DIR")); v != "" {
		return v
	}
	return "data"
}

func (a *app) destsDefault() []string {
	if v := strings.TrimSpace(a.getenv("RUNLOG_BACKUPS_DIR")); v != "" {
		return []string{v}
	}
	return nil
}

func (a *app) usageError(err error) int {
	fmt.Fprintf(a.stderr, "runlog-backup: %v\n", err)
	return runner.ExitUsage
}

// parse runs a flag set, returning (code, true) when the command should stop.
func parse(flags *flag.FlagSet, args []string) (int, bool) {
	if err := flags.Parse(args); err != nil {
		if errors.Is(err, flag.ErrHelp) {
			return runner.ExitOK, true
		}
		return runner.ExitUsage, true
	}
	if flags.NArg() > 0 {
		fmt.Fprintf(flags.Output(), "runlog-backup: unexpected argument %q\n", flags.Arg(0))
		return runner.ExitUsage, true
	}
	return 0, false
}

// ---------------------------------------------------------------- run

func (a *app) cmdRun(args []string) int {
	flags := a.flagSet("run")
	data := flags.String("data", a.dataDefault(), "the data folder")
	var dests multiFlag
	flags.Var(&dests, "to", "a destination folder (repeat for several)")

	daily, err := a.envInt("RUNLOG_BACKUP_KEEP", retention.Default.Daily, 1, 365)
	if err != nil {
		return a.usageError(err)
	}
	weekly, err := a.envInt("RUNLOG_BACKUP_KEEP_WEEKLY", retention.Default.Weekly, 0, 520)
	if err != nil {
		return a.usageError(err)
	}
	monthly, err := a.envInt("RUNLOG_BACKUP_KEEP_MONTHLY", retention.Default.Monthly, 0, 240)
	if err != nil {
		return a.usageError(err)
	}
	keepDaily := flags.Int("keep-daily", daily, "daily backups to keep")
	keepWeekly := flags.Int("keep-weekly", weekly, "weekly backups to keep")
	keepMonthly := flags.Int("keep-monthly", monthly, "monthly backups to keep")
	if code, stop := parse(flags, args); stop {
		return code
	}
	if len(dests) == 0 {
		dests = a.destsDefault()
	}
	if len(dests) == 0 {
		return a.usageError(errors.New("there is no destination: give --to, or set RUNLOG_BACKUPS_DIR"))
	}
	policy := retention.Policy{Daily: *keepDaily, Weekly: *keepWeekly, Monthly: *keepMonthly}
	if *keepDaily < 1 || *keepDaily > 365 {
		return a.usageError(errors.New("--keep-daily must be a whole number from 1 to 365"))
	}
	if *keepWeekly < 0 || *keepWeekly > 520 || *keepMonthly < 0 || *keepMonthly > 240 {
		return a.usageError(errors.New("--keep-weekly must be from 0 to 520 and --keep-monthly from 0 to 240"))
	}

	reports := runner.Run(runner.Config{DataDir: *data, Dests: dests, Policy: policy, Now: a.now})
	for _, r := range reports {
		st := r.Status
		if st.Backup != "" {
			fmt.Fprintf(a.stdout, "Backed up the database to %s (%s)\n", join(r.Dest, st.Backup), describe(st.Rows))
		}
		if st.Raw != nil && st.Raw.Copied+st.Raw.Unchanged+st.Raw.Failed > 0 {
			fmt.Fprintf(a.stdout, "Raw files in %s: %d copied, %d already there\n", join(r.Dest, "raw"), st.Raw.Copied, st.Raw.Unchanged)
		}
		for _, w := range st.Warnings {
			fmt.Fprintf(a.stderr, "Warning: %s\n", w)
		}
		for _, p := range st.Problems {
			fmt.Fprintf(a.stderr, "Backup failed: %s\n", p)
		}
	}
	return runner.WorstExit(reports)
}

// ---------------------------------------------------------------- restore

func (a *app) cmdRestore(args []string) int {
	flags := a.flagSet("restore")
	from := flags.String("from", "", "a backup file, or a folder of backups (the newest is used, with its raw/ folder)")
	to := flags.String("to", a.dataDefault(), "the data folder to fill (it must have no database yet)")
	rawFrom := flags.String("raw-from", "", "the raw folder to restore, when it is not <from>/raw")
	if code, stop := parse(flags, args); stop {
		return code
	}
	if *from == "" {
		return a.usageError(errors.New("restore needs --from: a backup file, or a folder of backups"))
	}

	found, err := restore.Find(*from)
	if err != nil {
		fmt.Fprintf(a.stderr, "Restore failed: %v\n", capital(err))
		return runner.ExitFailed
	}
	raw := found.Raw
	if *rawFrom != "" {
		raw = *rawFrom
		if info, err := os.Stat(raw); err != nil || !info.IsDir() {
			fmt.Fprintf(a.stderr, "Restore failed: There is no raw folder at %s.\n", raw)
			return runner.ExitFailed
		}
	}
	restored, err := restore.Restore(found.Backup, *to, raw)
	if err != nil {
		fmt.Fprintf(a.stderr, "Restore failed: %v\n", capital(err))
		return runner.ExitFailed
	}
	fmt.Fprintf(a.stdout, "Restored %s to %s\n", base(found.Backup), restored.Database)
	fmt.Fprintf(a.stdout, "  %s\n", describe(restored.Counts))
	for _, line := range tableLines(restored.Counts) {
		fmt.Fprintf(a.stdout, "    %s\n", line)
	}
	code := runner.ExitOK
	if restored.Raw != nil {
		fmt.Fprintf(a.stdout, "Raw files: %d copied, %d already there.\n", restored.Raw.Copied, restored.Raw.Unchanged)
		if restored.Raw.Failures > 0 {
			fmt.Fprintf(a.stderr, "Warning: %d raw files could not be restored (%s). `runlog backfill` fetches them from Garmin again.\n",
				restored.Raw.Failures, strings.Join(restored.Raw.Failed, "; "))
			code = runner.ExitWarnings
		}
	} else {
		fmt.Fprintln(a.stdout, "No raw files were restored. `runlog backfill` fetches them from Garmin again.")
	}
	fmt.Fprintln(a.stdout, "Next: `runlog init-db` brings it up to date if the app is newer than the backup.")
	return code
}

// ---------------------------------------------------------------- verify

func (a *app) cmdVerify(args []string) int {
	flags := a.flagSet("verify")
	from := flags.String("from", "", "a destination folder, or a backup file (default: the first destination)")
	if code, stop := parse(flags, args); stop {
		return code
	}
	place := *from
	if place == "" {
		if d := a.destsDefault(); len(d) > 0 {
			place = d[0]
		}
	}
	if place == "" {
		return a.usageError(errors.New("verify needs --from, or RUNLOG_BACKUPS_DIR"))
	}
	outcome, err := restore.Verify(place, a.now().UTC())
	if err != nil {
		fmt.Fprintf(a.stderr, "Verify failed: %v\n", capital(err))
		return runner.ExitFailed
	}
	fmt.Fprintf(a.stdout, "Verified %s: restored into a temporary folder, and it passed.\n", outcome.Backup)
	return runner.ExitOK
}

// ---------------------------------------------------------------- status

func (a *app) cmdStatus(args []string) int {
	flags := a.flagSet("status")
	var dests multiFlag
	flags.Var(&dests, "to", "a destination folder (repeat for several)")
	maxAge := flags.Duration("max-age", 36*time.Hour, "the oldest the newest backup may be")
	if code, stop := parse(flags, args); stop {
		return code
	}
	if len(dests) == 0 {
		dests = a.destsDefault()
	}
	if len(dests) == 0 {
		return a.usageError(errors.New("there is no destination: give --to, or set RUNLOG_BACKUPS_DIR"))
	}

	failed := false
	for _, dest := range dests {
		fmt.Fprintf(a.stdout, "%s\n", dest)
		st, err := status.Read(dest)
		switch {
		case errors.Is(err, fs.ErrNotExist):
			fmt.Fprintln(a.stdout, "  no status.json: the backup program has not run here yet")
			failed = true
		case err != nil:
			fmt.Fprintf(a.stdout, "  status.json could not be read: %v\n", err)
			failed = true
		default:
			fmt.Fprintf(a.stdout, "  last run: %s, %s\n", st.Finished.Format("2006-01-02 15:04 UTC"), map[bool]string{true: "ok", false: "FAILED"}[st.OK])
			for _, p := range st.Problems {
				fmt.Fprintf(a.stdout, "  problem: %s\n", p)
			}
			for _, w := range st.Warnings {
				fmt.Fprintf(a.stdout, "  warning: %s\n", w)
			}
			if !st.OK {
				failed = true
			}
			if st.Verify != nil {
				fmt.Fprintf(a.stdout, "  last verify: %s, %s\n", st.Verify.Finished.Format("2006-01-02 15:04 UTC"), map[bool]string{true: "ok", false: "FAILED " + st.Verify.Problem}[st.Verify.OK])
				if !st.Verify.OK {
					failed = true
				}
			}
		}
		newest, ok, listErr := store.Newest(dest)
		switch {
		case listErr != nil:
			fmt.Fprintf(a.stdout, "  the folder could not be read: %v\n", listErr)
			failed = true
		case !ok:
			fmt.Fprintln(a.stdout, "  there is no backup here")
			failed = true
		default:
			age := a.now().Sub(newest.Time)
			fmt.Fprintf(a.stdout, "  newest backup: %s (%s ago)\n", newest.Name, ago(age))
			if age > *maxAge {
				fmt.Fprintf(a.stdout, "  that is older than %s\n", *maxAge)
				failed = true
			}
		}
	}
	if failed {
		return runner.ExitFailed
	}
	return runner.ExitOK
}

// ---------------------------------------------------------------- small helpers

func join(dir, name string) string {
	return strings.TrimRight(dir, "/") + "/" + name
}

func base(path string) string {
	if i := strings.LastIndex(path, "/"); i >= 0 {
		return path[i+1:]
	}
	return path
}

// capital starts an error's text with a capital letter, as the app's messages do.
func capital(err error) string {
	text := err.Error()
	if text == "" {
		return text
	}
	return strings.ToUpper(text[:1]) + text[1:]
}

func describe(counts map[string]int64) string {
	var rows int64
	for _, n := range counts {
		rows += n
	}
	return fmt.Sprintf("%d tables, %d rows", len(counts), rows)
}

func tableLines(counts map[string]int64) []string {
	names := make([]string, 0, len(counts))
	for name := range counts {
		names = append(names, name)
	}
	sort.Strings(names)
	width := 0
	for _, name := range names {
		if len(name) > width {
			width = len(name)
		}
	}
	lines := make([]string, len(names))
	for i, name := range names {
		lines[i] = fmt.Sprintf("%-*s   %d", width, name, counts[name])
	}
	return lines
}

func ago(d time.Duration) string {
	switch {
	case d < 2*time.Minute:
		return "a moment"
	case d < 2*time.Hour:
		return fmt.Sprintf("%d minutes", int(d.Minutes()))
	case d < 48*time.Hour:
		return fmt.Sprintf("%d hours", int(d.Hours()))
	default:
		return fmt.Sprintf("%d days", int(d.Hours()/24))
	}
}
