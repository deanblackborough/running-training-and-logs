// Package runner is one backup run: for each destination, a verified copy of the database, the
// comparison with the previous backup, pruning, the copy of raw/, and status.json.
package runner

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/deanblackborough/running-training-and-logs/backup/internal/rawcopy"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/retention"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/shrink"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/snapshot"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/sqldb"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/status"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/store"
)

// Exit codes, shared with the command line.
const (
	ExitOK       = 0
	ExitFailed   = 1 // a destination got no backup
	ExitUsage    = 2
	ExitWarnings = 3 // a backup was made, but something needs a look
)

// Config is everything a run needs.
type Config struct {
	DataDir string
	Dests   []string
	Policy  retention.Policy
	Now     func() time.Time // time.Now when nil
}

// Report is what happened for one destination.
type Report struct {
	Dest   string
	Status status.Status
	Exit   int
}

// Run makes a backup into every destination. Each is independent: one that is not connected is
// reported and does not stop the others. It never panics on a bad destination, it reports it.
//
// The policy is checked first, once, before anything is made or touched: Run is the only thing that
// deletes backups, so a policy that could delete every one of them (no daily backups, or the
// Config's Policy left empty) is refused here whoever the caller is and whatever checked the
// settings before. Every destination is then reported as failed, with the reason.
func Run(cfg Config) []Report {
	now := time.Now
	if cfg.Now != nil {
		now = cfg.Now
	}
	policyErr := cfg.Policy.Validate()
	reports := make([]Report, 0, len(cfg.Dests))
	for _, dest := range cfg.Dests {
		st := runOne(cfg, dest, now().UTC(), policyErr)
		exit := ExitOK
		switch {
		case !st.OK:
			exit = ExitFailed
		case len(st.Warnings) > 0:
			exit = ExitWarnings
		}
		reports = append(reports, Report{Dest: dest, Status: st, Exit: exit})
	}
	return reports
}

// WorstExit is the exit code for a set of reports: any failure beats any warning.
func WorstExit(reports []Report) int {
	worst := ExitOK
	for _, r := range reports {
		if r.Exit == ExitFailed {
			return ExitFailed
		}
		if r.Exit == ExitWarnings {
			worst = ExitWarnings
		}
	}
	return worst
}

func runOne(cfg Config, dest string, now time.Time, policyErr error) status.Status {
	st := status.Status{Finished: now, Warnings: []string{}, Problems: []string{}}
	problem := func(format string, args ...any) { st.Problems = append(st.Problems, fmt.Sprintf(format, args...)) }
	warn := func(format string, args ...any) { st.Warnings = append(st.Warnings, fmt.Sprintf(format, args...)) }

	// The last verify survives a run: it says something about an earlier backup.
	if last, err := status.Read(dest); err == nil {
		st.Verify = last.Verify
	}

	if policyErr != nil {
		problem("Nothing was done: the retention policy is not safe to use (%v), because it could delete every backup.", policyErr)
		return finish(dest, st)
	}

	rawDir := filepath.Join(cfg.DataDir, "raw")
	if overlaps(dest, rawDir) {
		problem("The destination folder %s must be somewhere else: it is inside data/raw/ or holds it.", dest)
		return finish(dest, st)
	}

	previous, hadPrevious, listErr := store.Newest(dest)
	if listErr != nil {
		problem("%s could not be read: %v", dest, listErr)
		return finish(dest, st)
	}

	snap, err := snapshot.Take(filepath.Join(cfg.DataDir, "runlog.db"), dest, now)
	if err != nil {
		problem("%v", err)
	} else {
		st.Backup = filepath.Base(snap.Path)
		st.Rows = snap.Counts
		if snap.Recovered {
			warn("The database had an unfinished write from a crash, which only the app can repair. " +
				"This backup was made from a repaired temporary copy; the original was not touched.")
		}
		holdPruning := false
		if hadPrevious {
			findings, err := compareWithPrevious(previous, snap.Counts)
			if err != nil {
				warn("The previous backup %s could not be read to compare with: %v", previous.Name, err)
			}
			if len(findings) > 0 {
				holdPruning = true
				warn("The data shrank since %s: %s. This backup was made, but nothing was pruned this run. "+
					"If that was not on purpose, the older backups are still here.", previous.Name, join(findings))
			}
		}
		if !holdPruning {
			for _, message := range prune(dest, cfg.Policy) {
				warn("%s", message)
			}
		}
	}

	// The raw files are copied even when the database backup failed: they are independent.
	raw := rawcopy.Copy(rawDir, filepath.Join(dest, "raw"))
	st.Raw = &status.Raw{Copied: raw.Copied, Unchanged: raw.Unchanged, Failed: raw.Failures}
	if raw.Failures > 0 {
		more := ""
		if raw.StoppedEarly {
			more = " It stopped there."
		}
		warn("%d raw files could not be copied to %s (%s).%s",
			raw.Failures, filepath.Join(dest, "raw"), strings.Join(raw.Failed, "; "), more)
	}
	return finish(dest, st)
}

func finish(dest string, st status.Status) status.Status {
	st.OK = len(st.Problems) == 0
	if err := os.MkdirAll(dest, 0o700); err == nil {
		if err := status.Write(dest, st); err != nil {
			st.Warnings = append(st.Warnings, fmt.Sprintf("status.json could not be written: %v", err))
		}
	}
	return st
}

// compareWithPrevious lists the tables that shrank against the newest backup that was there
// before this run. A previous backup that cannot be read is an error, not a finding.
func compareWithPrevious(previous store.Backup, now map[string]int64) ([]shrink.Finding, error) {
	db, err := sqldb.Open(previous.Path, sqldb.ReadOnly)
	if err != nil {
		return nil, err
	}
	defer db.Close()
	was, err := sqldb.Counts(db)
	if err != nil {
		return nil, err
	}
	return shrink.Compare(was, now), nil
}

// prune removes the backups the policy does not keep, and says what it could not remove.
//
// It checks the policy itself, although Run already has: this is the one place a backup is
// deleted, and what keeps every backup from being deleted should not depend on how it was reached.
func prune(dest string, policy retention.Policy) (problems []string) {
	if err := policy.Validate(); err != nil {
		return []string{fmt.Sprintf("Old backups were not pruned, because the retention policy is not safe to use (%v).", err)}
	}
	all, err := store.List(dest)
	if err != nil {
		return []string{fmt.Sprintf("Old backups could not be pruned: %v", err)}
	}
	_, remove := retention.Select(all, policy)
	for _, old := range remove {
		if err := os.Remove(old.Path); err != nil && !errors.Is(err, os.ErrNotExist) {
			problems = append(problems, fmt.Sprintf("The old backup %s could not be removed: %v", old.Name, err))
		}
	}
	return problems
}

func join(findings []shrink.Finding) string {
	parts := make([]string, len(findings))
	for i, f := range findings {
		parts[i] = f.String()
	}
	return strings.Join(parts, ", ")
}

// overlaps is true when one folder is the other, or inside it.
func overlaps(a, b string) bool {
	a, b = resolve(a), resolve(b)
	return inside(a, b) || inside(b, a)
}

func inside(path, folder string) bool {
	rel, err := filepath.Rel(folder, path)
	return err == nil && rel != ".." && !strings.HasPrefix(rel, ".."+string(filepath.Separator))
}

// resolve makes a path absolute and follows links as far as the path exists.
func resolve(path string) string {
	abs, err := filepath.Abs(path)
	if err != nil {
		return path
	}
	// Resolve the deepest part that exists, so a destination that is not made yet still compares.
	rest := ""
	for p := abs; ; p = filepath.Dir(p) {
		if real, err := filepath.EvalSymlinks(p); err == nil {
			return filepath.Join(real, rest)
		}
		rest = filepath.Join(filepath.Base(p), rest)
		if filepath.Dir(p) == p {
			return abs
		}
	}
}
