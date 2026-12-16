// Command runlog-backup backs up and restores the runlog database. It is a separate program from
// the web app on purpose: it shares no code with it, talks to it only through files, and keeps
// working when the app does not. See docs/backup-service-plan.md.
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"io/fs"
	"os"
	"os/signal"
	"sort"
	"strconv"
	"strings"
	"syscall"
	"time"
	_ "time/tzdata" // so TZ=Europe/London works in an image that has no zone files

	"github.com/deanblackborough/running-training-and-logs/backup/internal/restore"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/retention"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/runner"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/schedule"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/status"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/store"
)

func main() {
	setUmask()
	// Signals are left alone here: Ctrl-C and `docker stop` stop every command at once, as they
	// would any program. Only `schedule` handles them, and only in cmdSchedule.
	a := &app{stdout: os.Stdout, stderr: os.Stderr, getenv: os.Getenv, now: time.Now, sleep: schedule.Sleep}
	os.Exit(a.run(os.Args[1:]))
}

// app is the command line, with everything it touches passed in so the tests can run it.
type app struct {
	stdout, stderr io.Writer
	getenv         func(string) string
	now            func() time.Time

	// Only `schedule` uses these: when to stop, and how to wait. The tests give it a clock that
	// moves when it sleeps. When ctx is not set, it stops on the first Ctrl-C or SIGTERM
	// (stopOnSignal), and runs until then.
	ctx   context.Context
	sleep func(context.Context, time.Duration) error
}

const usage = `Usage: runlog-backup COMMAND [OPTIONS]

Commands:
  run       Back up the database (and a copy of raw/) into each destination, then prune.
  schedule  Back up every day at a set time, until stopped. Catches up after downtime, tries
            again an hour after a failure, and restores the newest backup once a week to check it.
  restore   Fill an empty data folder from a backup.
  verify    Restore the newest backup into a temporary folder and check it.
  status    Say whether backups are happening. Exits 1 if they are not.

Settings come from options, or from the environment when an option is not given:
  --data DIR           RUNLOG_DATA_DIR          the data folder (default: data)
  --to DIR             RUNLOG_BACKUPS_DIR       a destination; repeat for several
  --keep-daily N       RUNLOG_BACKUP_KEEP       daily backups to keep, 1 to 365 (default 14)
  --keep-weekly N      RUNLOG_BACKUP_KEEP_WEEKLY   weekly backups to keep, 0 to 520 (default 8)
  --keep-monthly N     RUNLOG_BACKUP_KEEP_MONTHLY  monthly backups to keep, 0 to 240 (default 12)
  --at HH:MM           RUNLOG_BACKUP_TIME       schedule only: the time of day, or 'off' (default 06:30)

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
	case "schedule":
		return a.cmdSchedule(args[1:])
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

// ---------------------------------------------------------------- run and schedule

// runSettings are the options `run` and `schedule` share.
type runSettings struct {
	data                   *string
	dests                  multiFlag
	daily, weekly, monthly *int
}

// addRunSettings adds them to flags. A bad environment variable is an error here, before any
// option is read, and names the variable.
func (a *app) addRunSettings(flags *flag.FlagSet) (*runSettings, error) {
	daily, err := a.envInt("RUNLOG_BACKUP_KEEP", retention.Default.Daily, 1, 365)
	if err != nil {
		return nil, err
	}
	weekly, err := a.envInt("RUNLOG_BACKUP_KEEP_WEEKLY", retention.Default.Weekly, 0, 520)
	if err != nil {
		return nil, err
	}
	monthly, err := a.envInt("RUNLOG_BACKUP_KEEP_MONTHLY", retention.Default.Monthly, 0, 240)
	if err != nil {
		return nil, err
	}
	s := &runSettings{}
	s.data = flags.String("data", a.dataDefault(), "the data folder")
	flags.Var(&s.dests, "to", "a destination folder (repeat for several)")
	s.daily = flags.Int("keep-daily", daily, "daily backups to keep")
	s.weekly = flags.Int("keep-weekly", weekly, "weekly backups to keep")
	s.monthly = flags.Int("keep-monthly", monthly, "monthly backups to keep")
	return s, nil
}

// config checks the settings once the flags are parsed, and makes what the runner needs.
//
// These checks are the front door: they refuse at once, with exit 2 and the name of the flag, and
// they hold the upper limits, which only guard against typing 3650. They are not what keeps every
// backup from being deleted: runner.Run checks the policy again, where the deleting happens, so
// editing this function cannot take that protection away (a test keeps the two in step).
func (s *runSettings) config(a *app) (runner.Config, error) {
	dests := []string(s.dests)
	if len(dests) == 0 {
		dests = a.destsDefault()
	}
	if len(dests) == 0 {
		return runner.Config{}, errors.New("there is no destination: give --to, or set RUNLOG_BACKUPS_DIR")
	}
	if *s.daily < 1 || *s.daily > 365 {
		return runner.Config{}, errors.New("--keep-daily must be a whole number from 1 to 365")
	}
	if *s.weekly < 0 || *s.weekly > 520 || *s.monthly < 0 || *s.monthly > 240 {
		return runner.Config{}, errors.New("--keep-weekly must be from 0 to 520 and --keep-monthly from 0 to 240")
	}
	return runner.Config{
		DataDir: *s.data,
		Dests:   dests,
		Policy:  retention.Policy{Daily: *s.daily, Weekly: *s.weekly, Monthly: *s.monthly},
		Now:     a.now,
	}, nil
}

func (a *app) cmdRun(args []string) int {
	flags := a.flagSet("run")
	settings, err := a.addRunSettings(flags)
	if err != nil {
		return a.usageError(err)
	}
	if code, stop := parse(flags, args); stop {
		return code
	}
	cfg, err := settings.config(a)
	if err != nil {
		return a.usageError(err)
	}
	reports := runner.Run(cfg)
	a.printReports(reports)
	return runner.WorstExit(reports)
}

// printReports says what a run did: what went well on stdout, what needs a look on stderr.
func (a *app) printReports(reports []runner.Report) {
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
}

// stopOnSignal is a context that ends on the first Ctrl-C or SIGTERM (what `docker stop` sends).
// For `schedule` that means it stops between runs, not in the middle of one: a backup in progress
// finishes first. The signals are then given back to the system, so a second one ends the program
// at once, as it would any other: a backup that is stuck can still be stopped. Killing a backup
// half way is safe, because it is written under a temporary name and only renamed when whole.
//
// Only `schedule` asks for this. If every command did, none of them could be stopped while it was
// busy, because nothing in them looks at the context.
func stopOnSignal() (context.Context, context.CancelFunc) {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	go func() {
		<-ctx.Done()
		stop()
	}()
	return ctx, stop
}

// cmdSchedule backs up every day until it is stopped. It exits 0 when stopped, and 2 straight
// away if a setting is wrong, so a typo in .env shows up in the container's log and not as a
// backup that quietly never happens.
func (a *app) cmdSchedule(args []string) int {
	flags := a.flagSet("schedule")
	settings, err := a.addRunSettings(flags)
	if err != nil {
		return a.usageError(err)
	}
	atText := flags.String("at", a.getenv("RUNLOG_BACKUP_TIME"), "the time of day to back up, like 06:30, or 'off'")
	if code, stop := parse(flags, args); stop {
		return code
	}
	cfg, err := settings.config(a)
	if err != nil {
		return a.usageError(err)
	}
	at, on, err := schedule.Parse(*atText, schedule.Default)
	if err != nil {
		name := "RUNLOG_BACKUP_TIME"
		flags.Visit(func(f *flag.Flag) {
			if f.Name == "at" {
				name = "--at"
			}
		})
		return a.usageError(fmt.Errorf("%s %v", name, err))
	}

	ctx, sleep := a.ctx, a.sleep
	if ctx == nil {
		var stop context.CancelFunc
		ctx, stop = stopOnSignal()
		defer stop()
	}
	if sleep == nil {
		sleep = schedule.Sleep
	}
	logf := func(format string, args ...any) { fmt.Fprintf(a.stdout, format+"\n", args...) }
	if on {
		logf("Backing up %s to %s every day at %s (%s).", cfg.DataDir, strings.Join(cfg.Dests, ", "), at, a.now().Format("MST"))
	}
	schedule.Loop(ctx, schedule.Config{
		At: at, On: on, Dests: cfg.Dests, Now: a.now, Sleep: sleep, Logf: logf,
		Run: func() { a.printReports(runner.Run(cfg)) },
		Verify: func(dest string) {
			outcome, err := restore.Verify(dest, a.now().UTC())
			if err != nil {
				fmt.Fprintf(a.stderr, "Verify failed: %s\n", capital(err))
				return
			}
			logf("Verified %s: restored into a temporary folder, and it passed.", outcome.Backup)
		},
	})
	return runner.ExitOK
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
	// With RUNLOG_BACKUP_TIME=off nothing backs up by itself, so a backup that is getting old is
	// what was asked for, and the age is not checked (unless --max-age says otherwise).
	defaultAge := 36 * time.Hour
	if _, on, err := schedule.Parse(a.getenv("RUNLOG_BACKUP_TIME"), schedule.Default); err == nil && !on {
		defaultAge = 0
	}
	maxAge := flags.Duration("max-age", defaultAge, "the oldest the newest backup may be (0 means do not check)")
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
			if *maxAge > 0 && age > *maxAge {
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
