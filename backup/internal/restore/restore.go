// Package restore puts a backup back, and tries doing so to prove a backup can be restored.
//
// Restore only ever fills a data folder that has no database yet, so it can never replace a working
// one with an older copy. That is checked first, to refuse early and say why, and again by the last
// step, which gives the restored file its name only if nothing has it (by making a hard link, so the
// disk has to be one that can): a database can appear while a large restore is running (the app
// starting, init-db), and the first check would be out of date.
// The backup is checked before anything is written and the restored database after, and nothing
// half-written is left behind. It needs this program and the files: not the app, not Python.
package restore

import (
	"errors"
	"fmt"
	"io/fs"
	"maps"
	"os"
	"path/filepath"
	"time"

	"github.com/deanblackborough/running-training-and-logs/backup/internal/fsx"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/rawcopy"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/sqldb"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/status"
	"github.com/deanblackborough/running-training-and-logs/backup/internal/store"
)

// DatabaseName is the database's file name in the data folder.
const DatabaseName = "runlog.db"

// Test hooks. beforeCheck runs on the restored copy before it is checked; integrityCheck is
// SQLite's check, which a test can replace to get the answer a damaged file gives; publish gives the
// finished file its name, which a test can replace to get the answer a disk without links gives.
var (
	beforeCheck    func(part string)
	integrityCheck = sqldb.Integrity
	publish        = fsx.RenameNoReplace
)

// Found is a backup to restore and the raw folder that goes with it.
type Found struct {
	Backup string
	Raw    string // empty when there is no raw folder
}

// Find resolves `place`: a backup file, or a folder of backups, in which case the newest is used
// together with its raw/ subfolder when there is one (which is what a destination looks like).
func Find(place string) (Found, error) {
	info, err := os.Stat(place)
	if err != nil {
		return Found{}, fmt.Errorf("there is no backup at %s", place)
	}
	if info.IsDir() {
		newest, ok, err := store.Newest(place)
		if err != nil {
			return Found{}, err
		}
		if !ok {
			return Found{}, fmt.Errorf("there is no backup (runlog-YYYYMMDD-HHMMSS.db) in %s", place)
		}
		found := Found{Backup: newest.Path}
		if raw := filepath.Join(place, "raw"); fsx.IsDir(raw) {
			found.Raw = raw
		}
		return found, nil
	}
	if !info.Mode().IsRegular() {
		return Found{}, fmt.Errorf("there is no backup at %s", place)
	}
	return Found{Backup: place}, nil
}

// Restored is what a restore did.
type Restored struct {
	Database string
	Counts   map[string]int64
	Raw      *rawcopy.Result // nil when no raw files were given
}

// Restore puts `backup` into dataDir as runlog.db and, when rawFrom is not empty, fills
// dataDir/raw/ from that folder.
func Restore(backup, dataDir, rawFrom string) (*Restored, error) {
	target := filepath.Join(dataDir, DatabaseName)
	exists, err := fsx.Exists(target)
	if err != nil {
		return nil, fmt.Errorf("%w, so nothing was restored and nothing was replaced", err)
	}
	if exists {
		return nil, fmt.Errorf("there is already a database at %s. Restore only fills an empty data folder: "+
			"stop the app and move that file aside first if you want to replace it", target)
	}
	name := filepath.Base(backup)
	if _, err := os.Stat(backup); err != nil {
		return nil, fmt.Errorf("there is no backup at %s", backup)
	}
	source, err := sqldb.Open(backup, sqldb.ReadOnly)
	if err != nil {
		return nil, fmt.Errorf("%s could not be opened (%v)", name, err)
	}
	defer source.Close()

	// Check the backup before anything is written.
	if err := integrityCheck(source); err != nil {
		var damaged *sqldb.IntegrityError
		if errors.As(err, &damaged) {
			return nil, fmt.Errorf("%s failed SQLite's integrity check, so it was not used", name)
		}
		return nil, fmt.Errorf("%s is not a database runlog can read (%v)", name, err)
	}
	counts, err := sqldb.Counts(source)
	if err != nil {
		return nil, fmt.Errorf("%s is not a database runlog can read (%v)", name, err)
	}

	if err := os.MkdirAll(dataDir, 0o700); err != nil {
		return nil, fmt.Errorf("could not make %s: %w", dataDir, err)
	}
	part := fsx.PartName(target)
	_ = os.Remove(part)
	defer os.Remove(part) // the temporary name: after a restore that worked it is only a second name for the finished file
	if _, err := source.Exec("VACUUM INTO " + sqldb.QuoteLiteral(part)); err != nil {
		return nil, fmt.Errorf("could not write %s: %w", target, err)
	}
	if beforeCheck != nil {
		beforeCheck(part)
	}
	if err := checkRestored(part, counts); err != nil {
		return nil, err
	}
	if err := os.Chmod(part, 0o600); err != nil {
		return nil, fmt.Errorf("could not write %s: %w", target, err)
	}
	if err := fsx.SyncFile(part); err != nil {
		return nil, fmt.Errorf("could not write %s: %w", target, err)
	}
	if err := publish(part, target); err != nil {
		if errors.Is(err, fsx.ErrNoLinks) {
			return nil, fmt.Errorf("could not write %s: %w. Restore finishes by making a hard link, which is how "+
				"it makes sure it never replaces a database that appears while it is running. Restore into a "+
				"folder on a disk that can make them, then move runlog.db into place", target, err)
		}
		if errors.Is(err, fs.ErrExist) {
			return nil, fmt.Errorf("a database appeared at %s while the backup was being restored, so nothing was "+
				"replaced and nothing was restored. Stop the app, move that file aside if it is not wanted, and "+
				"run the restore again", target)
		}
		return nil, fmt.Errorf("could not write %s: %w", target, err)
	}
	fsx.SyncDir(dataDir)

	restored := &Restored{Database: target, Counts: counts}
	if rawFrom != "" {
		result := rawcopy.Copy(rawFrom, filepath.Join(dataDir, "raw"))
		restored.Raw = &result
	}
	return restored, nil
}

func checkRestored(part string, want map[string]int64) error {
	db, err := sqldb.Open(part, sqldb.ReadOnly)
	if err != nil {
		return err
	}
	defer db.Close()
	if err := sqldb.Integrity(db); err != nil {
		return fmt.Errorf("the restored database %w", err)
	}
	got, err := sqldb.Counts(db)
	if err != nil {
		return fmt.Errorf("the restored database could not be read: %w", err)
	}
	if !maps.Equal(got, want) {
		return errors.New("the restored database does not hold the same rows as the backup")
	}
	return nil
}

// Verify restores the newest backup in a destination into a temporary folder, checks it, and
// throws the folder away. It compares what it finds with what the last run recorded in
// status.json, so a backup that was damaged after it was made is caught, and it records the
// outcome there when there is a status file. The returned error is non-nil when the check failed.
func Verify(place string, now time.Time) (*status.Verify, error) {
	outcome := &status.Verify{Finished: now}
	problem := func(err error) (*status.Verify, error) {
		outcome.Problem = err.Error()
		record(place, outcome)
		return outcome, err
	}

	found, err := Find(place)
	if err != nil {
		return problem(err)
	}
	outcome.Backup = filepath.Base(found.Backup)
	scratch, err := os.MkdirTemp("", "runlog-verify-")
	if err != nil {
		return problem(fmt.Errorf("there is nowhere to try the restore: %w", err))
	}
	defer os.RemoveAll(scratch)
	restored, err := Restore(found.Backup, scratch, "")
	if err != nil {
		return problem(err)
	}
	if last, err := status.Read(place); err == nil && last.Backup == outcome.Backup && last.Rows != nil &&
		!maps.Equal(last.Rows, restored.Counts) {
		return problem(fmt.Errorf("%s does not hold the rows the last run recorded for it: it has changed since it was made", outcome.Backup))
	}
	outcome.OK = true
	record(place, outcome)
	return outcome, nil
}

// record saves a verify outcome in status.json, when the folder has one.
func record(place string, outcome *status.Verify) {
	info, err := os.Stat(place)
	if err != nil || !info.IsDir() {
		return
	}
	last, err := status.Read(place)
	if err != nil {
		return
	}
	last.Verify = outcome
	_ = status.Write(place, last)
}
