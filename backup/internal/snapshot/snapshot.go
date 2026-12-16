// Package snapshot makes one verified copy of the database. It is the heart of the program.
//
// The live database is only ever opened read-only, and the copy is made by VACUUM INTO, which
// takes one consistent snapshot in a single read transaction. The copy is written under a
// temporary name, checked, flushed to disk and only then renamed to runlog-YYYYMMDD-HHMMSS.db, so
// a half-written backup can never have a real name.
//
// A crash can leave the database with an unfinished write (a "hot journal"), which a read-only
// reader cannot roll back. That is exactly what a crash-looping app produces, so it must not stop
// a backup: the database and its journal are copied to a temporary folder, repaired there, and the
// backup is made from that copy. The original is never touched.
package snapshot

import (
	"errors"
	"fmt"
	"io/fs"
	"maps"
	"os"
	"path/filepath"
	"time"

	"github.com/deanblackborough/running-training-and-logs/backup/internal/fsx"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/sqldb"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/store"
)

// Result is what a successful snapshot made.
type Result struct {
	Path      string           // the backup, with its real name
	Counts    map[string]int64 // rows in every table of the backup
	Recovered bool             // made from a repaired temporary copy (see the package comment)
	Attempts  int              // 1 unless the database changed while it was being copied
}

// Variables rather than constants so the tests can change them.
var (
	maxAttempts = 3
	pause       = 200 * time.Millisecond

	// Test hooks. afterCopy runs once the copy is made and before the source is counted again;
	// beforeCheck runs before the finished copy is checked.
	afterCopy   func(attempt int)
	beforeCheck func(part string)
)

var errChanged = errors.New("the database changed while it was being copied")

// Take copies the database at dbPath into destDir as a backup named for `now`. The copy is checked
// (SQLite's integrity check, and the right number of rows in every table) or it is deleted.
//
// VACUUM INTO takes one atomic snapshot, so a write to the database while it is copied cannot make
// the copy torn. It can only make the copy differ from a count taken a moment earlier. So the
// source is counted before and after, and a copy is accepted when every table's count is between
// the two. A copy that is outside them although the database changed is tried again; one that is
// wrong while the database was quiet is an error.
func Take(dbPath, destDir string, now time.Time) (*Result, error) {
	if _, err := os.Stat(dbPath); err != nil {
		if errors.Is(err, fs.ErrNotExist) {
			return nil, fmt.Errorf("there is no database at %s. Run `runlog init-db` first", dbPath)
		}
		return nil, err
	}
	if err := os.MkdirAll(destDir, 0o700); err != nil {
		return nil, err
	}
	name := store.Name(now)
	target := filepath.Join(destDir, name)
	exists, err := fsx.Exists(target)
	if err != nil {
		return nil, fmt.Errorf("%w, so no backup was made", err)
	}
	if exists {
		return nil, fmt.Errorf("%s already exists. Wait a second and try again", name)
	}
	part := fsx.PartName(target)
	defer os.Remove(part) // a no-op once it has been renamed

	for attempt := 1; attempt <= maxAttempts; attempt++ {
		if attempt > 1 {
			time.Sleep(pause)
		}
		before, after, recovered, err := copyOnce(dbPath, part, attempt)
		if errors.Is(err, errChanged) {
			continue
		}
		if err != nil {
			return nil, err
		}
		got, err := check(part)
		if err != nil {
			return nil, err
		}
		if !within(got, before, after) {
			if maps.Equal(before, after) {
				return nil, errors.New("the backup does not hold the same rows as the database")
			}
			continue // the database was changing, and the copy matched neither count
		}
		if err := finish(part, target); err != nil {
			return nil, err
		}
		return &Result{Path: target, Counts: got, Recovered: recovered, Attempts: attempt}, nil
	}
	return nil, fmt.Errorf("the database kept changing while it was copied (%d tries). Run the backup again", maxAttempts)
}

// within reports whether a copy's counts are what the database could have held at the moment it
// was copied, given its counts just before and just after. A table that exists in only one of the
// two was made or dropped meanwhile (a migration), so the copy may or may not have it.
func within(got, before, after map[string]int64) bool {
	for table, n := range got {
		lo, inBefore := before[table]
		hi, inAfter := after[table]
		if !inBefore || !inAfter {
			continue
		}
		if lo > hi {
			lo, hi = hi, lo
		}
		if n < lo || n > hi {
			return false
		}
	}
	for table := range before {
		if _, inAfter := after[table]; !inAfter {
			continue
		}
		if _, inGot := got[table]; !inGot {
			return false
		}
	}
	return true
}

// copyOnce makes one copy into part and returns the source's counts from just before and just
// after it. It returns errChanged when the pair of files being repaired changed under it.
func copyOnce(dbPath, part string, attempt int) (before, after map[string]int64, recovered bool, err error) {
	_ = os.Remove(part)
	src, err := sqldb.Open(dbPath, sqldb.ReadOnly)
	if err != nil {
		return nil, nil, false, err
	}
	defer src.Close()

	before, err = sqldb.Counts(src)
	if err == nil {
		_, err = src.Exec("VACUUM INTO " + sqldb.QuoteLiteral(part))
	}
	if sqldb.IsReadOnly(err) {
		src.Close()
		counts, recoverErr := recoverCopy(dbPath, part, err)
		return counts, counts, true, recoverErr
	}
	if err != nil {
		return nil, nil, false, fmt.Errorf("copying %s: %w", dbPath, err)
	}
	if afterCopy != nil {
		afterCopy(attempt)
	}
	after, err = sqldb.Counts(src)
	if err != nil {
		return nil, nil, false, fmt.Errorf("counting %s: %w", dbPath, err)
	}
	return before, after, false, nil
}

// fileState is enough to tell whether a file changed between two looks.
type fileState struct {
	exists bool
	size   int64
	mtime  int64
}

func stat(path string) fileState {
	info, err := os.Stat(path)
	if err != nil {
		return fileState{}
	}
	return fileState{exists: true, size: info.Size(), mtime: info.ModTime().UnixNano()}
}

// recoverCopy makes the copy from a repaired temporary copy of the database and its journal. cause
// is what the read-only reader said, which is returned when there is no journal to recover from.
func recoverCopy(dbPath, part string, cause error) (map[string]int64, error) {
	journal := dbPath + "-journal"
	dbBefore, journalBefore := stat(dbPath), stat(journal)
	if !journalBefore.exists {
		return nil, fmt.Errorf("copying %s: %w", dbPath, cause)
	}
	dir, err := os.MkdirTemp("", "runlog-recover-")
	if err != nil {
		return nil, fmt.Errorf("the database needs repairing before it can be copied, and there is nowhere to do it: %w", err)
	}
	defer os.RemoveAll(dir)
	scratch := filepath.Join(dir, "runlog.db")
	if err := fsx.CopyFile(journal, scratch+"-journal", 0o600); err != nil {
		return nil, fmt.Errorf("copying the journal to repair the database: %w", err)
	}
	if err := fsx.CopyFile(dbPath, scratch, 0o600); err != nil {
		return nil, fmt.Errorf("copying the database to repair it: %w", err)
	}
	// If either file changed while we read them, the pair is not one crash's state: the app has
	// started again and repaired the database itself. Start over and take it normally.
	if stat(dbPath) != dbBefore || stat(journal) != journalBefore {
		return nil, errChanged
	}
	repaired, err := sqldb.Open(scratch, sqldb.ReadWrite)
	if err != nil {
		return nil, err
	}
	defer repaired.Close()
	counts, err := sqldb.Counts(repaired) // the first read rolls the journal back, in the copy
	if err != nil {
		return nil, fmt.Errorf("repairing the copy of %s: %w", dbPath, err)
	}
	if _, err := repaired.Exec("VACUUM INTO " + sqldb.QuoteLiteral(part)); err != nil {
		return nil, fmt.Errorf("copying the repaired database: %w", err)
	}
	return counts, nil
}

// check opens the finished copy, makes sure it is sound, and returns what it holds.
func check(part string) (map[string]int64, error) {
	if beforeCheck != nil {
		beforeCheck(part)
	}
	made, err := sqldb.Open(part, sqldb.ReadOnly)
	if err != nil {
		return nil, err
	}
	defer made.Close()
	if err := sqldb.Integrity(made); err != nil {
		return nil, fmt.Errorf("the backup %w", err)
	}
	got, err := sqldb.Counts(made)
	if err != nil {
		return nil, fmt.Errorf("the backup could not be read: %w", err)
	}
	return got, nil
}

// finish makes the copy private, flushes it to disk and gives it its real name.
func finish(part, target string) error {
	if err := os.Chmod(part, 0o600); err != nil {
		return err
	}
	if err := fsx.SyncFile(part); err != nil {
		return err
	}
	if err := os.Rename(part, target); err != nil {
		return err
	}
	fsx.SyncDir(filepath.Dir(target))
	return nil
}
