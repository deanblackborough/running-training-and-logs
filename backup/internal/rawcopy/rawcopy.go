// Package rawcopy copies data/raw/ (what Garmin sent, which the database can be rebuilt from) into
// a destination. It copies only what is new or changed, never deletes anything from the copy (so a
// file that is later lost from data/raw/ is still in the copy), and writes each file under a
// temporary name until it is whole.
package rawcopy

import (
	"errors"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"time"
)

const (
	// SameTimeWithin: a copy whose time differs from the original's by less than this counts as the
	// same file, because some disks and network shares keep times to the nearest two seconds.
	SameTimeWithin = 2 * time.Second
	// MostFailures: after this many files that could not be copied (a disk that isn't connected
	// fails every one) the copy stops and says so, instead of trying thousands more.
	MostFailures = 20
	// shown is how many failures are described, with the reason.
	shown = 5
)

// flush makes a file's contents reach the disk. It is a variable so a test can see when it is
// called and make it fail.
var flush = (*os.File).Sync

// Result is what a copy did.
type Result struct {
	Copied       int
	Unchanged    int
	BytesCopied  int64
	Failed       []string // the first few, with the reason
	Failures     int      // how many in all
	StoppedEarly bool
}

// Copy copies new and changed files from src into dst. A src that is not a folder copies nothing
// and makes no folder. Links are not followed.
func Copy(src, dst string) Result {
	var r Result
	if info, err := os.Stat(src); err != nil || !info.IsDir() {
		return r
	}
	_ = filepath.WalkDir(src, func(path string, d fs.DirEntry, err error) error {
		rel, relErr := filepath.Rel(src, path)
		if relErr != nil {
			rel = path
		}
		if err != nil { // a folder that cannot be read
			if errors.Is(err, fs.ErrNotExist) {
				return nil
			}
			note(&r, rel, reason(err))
			if d != nil && d.IsDir() {
				return fs.SkipDir
			}
			return nil
		}
		if !d.Type().IsRegular() { // folders are walked into; links and special files are skipped
			return nil
		}
		copyOne(&r, path, filepath.Join(dst, rel), rel)
		if r.Failures >= MostFailures {
			r.StoppedEarly = true
			return filepath.SkipAll
		}
		return nil
	})
	return r
}

func copyOne(r *Result, from, to, rel string) {
	info, err := os.Stat(from)
	if err != nil {
		if !errors.Is(err, fs.ErrNotExist) { // gone while we were looking: nothing to copy
			note(r, rel, reason(err))
		}
		return
	}
	if sameFile(to, info) {
		r.Unchanged++
		return
	}
	if err := os.MkdirAll(filepath.Dir(to), 0o700); err != nil {
		note(r, rel, reason(err))
		return
	}
	part := filepath.Join(filepath.Dir(to), "."+filepath.Base(to)+".part")
	err = write(from, part, info.ModTime())
	if err == nil {
		err = os.Rename(part, to)
	}
	if err != nil {
		os.Remove(part)
		if errors.Is(err, fs.ErrNotExist) {
			if _, statErr := os.Lstat(from); statErr != nil {
				return // the original went while we were copying it
			}
		}
		note(r, rel, reason(err))
		return
	}
	r.Copied++
	r.BytesCopied += info.Size()
}

// write copies from into part and gives it the original's modification time, which is how the next
// copy knows it is the same file.
//
// The order matters. A copy with the right size and time is trusted for good, so the data has to be
// on the disk before the file gets that time and its real name. If the power went in between, the
// result would be a file that looks right, is partly empty, and is never copied again. Flushed
// first, the worst a power cut can leave is a hidden .part file, or a file whose time is wrong, and
// both are copied again by the next run.
func write(from, part string, mtime time.Time) error {
	in, err := os.Open(from)
	if err != nil {
		return err
	}
	defer in.Close()
	out, err := os.OpenFile(part, os.O_WRONLY|os.O_CREATE|os.O_TRUNC, 0o600)
	if err != nil {
		return err
	}
	if _, err := io.Copy(out, in); err != nil {
		out.Close()
		return err
	}
	if err := flush(out); err != nil {
		out.Close()
		return err
	}
	if err := out.Close(); err != nil {
		return err
	}
	return os.Chtimes(part, mtime, mtime)
}

func sameFile(copyPath string, original os.FileInfo) bool {
	info, err := os.Stat(copyPath)
	if err != nil {
		return false
	}
	gap := info.ModTime().Sub(original.ModTime())
	if gap < 0 {
		gap = -gap
	}
	return info.Size() == original.Size() && gap < SameTimeWithin
}

func note(r *Result, rel, why string) {
	r.Failures++
	if len(r.Failed) < shown {
		r.Failed = append(r.Failed, rel+": "+why)
	}
}

// reason is the operating system's own words for what went wrong ("permission denied").
func reason(err error) string {
	var pe *fs.PathError
	if errors.As(err, &pe) {
		return pe.Err.Error()
	}
	return err.Error()
}
