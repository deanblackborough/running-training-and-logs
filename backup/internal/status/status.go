// Package status is status.json: what the last run did, written last and by rename so the app
// never reads half of it. The app reads this file and the backups' names, and nothing else of ours.
package status

import (
	"encoding/json"
	"os"
	"path/filepath"
	"time"

	"github.com/deanblackborough/running-training-and-logs/backup/internal/fsx"
)

// File is the name of the status file, in each destination folder.
const File = "status.json"

// Schema is bumped when a field changes meaning. Adding a field does not need it.
const Schema = 1

// Raw is what copying data/raw/ did.
type Raw struct {
	Copied    int `json:"copied"`
	Unchanged int `json:"unchanged"`
	Failed    int `json:"failed"`
}

// Verify is the outcome of the last `verify`.
type Verify struct {
	Finished time.Time `json:"finished"`
	OK       bool      `json:"ok"`
	Backup   string    `json:"backup,omitempty"`
	Problem  string    `json:"problem,omitempty"`
}

// Status is the whole file.
type Status struct {
	Schema   int              `json:"schema"`
	Finished time.Time        `json:"finished"`
	OK       bool             `json:"ok"` // false when there are problems
	Backup   string           `json:"backup,omitempty"`
	Rows     map[string]int64 `json:"rows,omitempty"`
	Raw      *Raw             `json:"raw,omitempty"`
	Warnings []string         `json:"warnings"` // a backup was made, but something needs a look
	Problems []string         `json:"problems"` // the run failed
	Verify   *Verify          `json:"verify,omitempty"`
}

// Read loads the status file from a destination folder. The error is os.ErrNotExist (test it with
// errors.Is) when no run has written one yet.
func Read(dir string) (Status, error) {
	var s Status
	data, err := os.ReadFile(filepath.Join(dir, File))
	if err != nil {
		return s, err
	}
	err = json.Unmarshal(data, &s)
	return s, err
}

// Write saves the status file into a destination folder, whole or not at all.
func Write(dir string, s Status) error {
	s.Schema = Schema
	s.Finished = s.Finished.UTC().Truncate(time.Second)
	if s.Verify != nil {
		v := *s.Verify
		v.Finished = v.Finished.UTC().Truncate(time.Second)
		s.Verify = &v
	}
	if s.Warnings == nil {
		s.Warnings = []string{}
	}
	if s.Problems == nil {
		s.Problems = []string{}
	}
	data, err := json.MarshalIndent(s, "", "  ")
	if err != nil {
		return err
	}
	return fsx.WriteAtomic(filepath.Join(dir, File), append(data, '\n'), 0o600)
}
