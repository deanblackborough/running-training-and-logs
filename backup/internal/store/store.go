// Package store is what a backup folder looks like: files named runlog-YYYYMMDD-HHMMSS.db (the
// time is UTC), the same names the Python app has always used, so old backups keep working and
// either side can read the other's.
package store

import (
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"
)

// Layout is the time layout of a backup's name, without the ".db".
const Layout = "runlog-20060102-150405"

// Backup is one backup file in a folder.
type Backup struct {
	Name string
	Path string
	Time time.Time // when it was made (UTC), read from its name
}

// Name is the file name for a backup made at t.
func Name(t time.Time) string {
	return t.UTC().Format(Layout) + ".db"
}

// Moment is when a backup was made, from its name. ok is false for a name that only looks like
// one (runlog-20261399-999999.db) or is not one.
func Moment(name string) (t time.Time, ok bool) {
	stem, found := strings.CutSuffix(name, ".db")
	if !found {
		return time.Time{}, false
	}
	t, err := time.Parse(Layout, stem)
	if err != nil {
		return time.Time{}, false
	}
	return t.UTC(), true
}

// List is the backups in a folder, newest first. A folder that is not there has none. Anything
// else in the folder (the raw/ folder, status.json, half-written .part files, a file named almost
// like a backup) is ignored, which is also what keeps pruning from ever touching it.
func List(dir string) ([]Backup, error) {
	entries, err := os.ReadDir(dir)
	if err != nil {
		if errors.Is(err, fs.ErrNotExist) {
			return nil, nil
		}
		return nil, err
	}
	var found []Backup
	for _, entry := range entries {
		if !entry.Type().IsRegular() {
			continue
		}
		moment, ok := Moment(entry.Name())
		if !ok {
			continue
		}
		found = append(found, Backup{Name: entry.Name(), Path: filepath.Join(dir, entry.Name()), Time: moment})
	}
	sort.Slice(found, func(i, j int) bool {
		if !found[i].Time.Equal(found[j].Time) {
			return found[i].Time.After(found[j].Time)
		}
		return found[i].Name > found[j].Name
	})
	return found, nil
}

// Newest is the newest backup in a folder, if there is one.
func Newest(dir string) (Backup, bool, error) {
	all, err := List(dir)
	if err != nil || len(all) == 0 {
		return Backup{}, false, err
	}
	return all[0], true, nil
}
