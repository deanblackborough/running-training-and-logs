// Package fsx holds the few file operations the program does more than once: making a file whole
// before it gets its real name, so a half-written file never looks like a real one.
package fsx

import (
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"syscall"
)

// SyncFile flushes a file's contents to disk.
func SyncFile(path string) error {
	f, err := os.OpenFile(path, os.O_RDWR, 0)
	if err != nil {
		return err
	}
	if err := f.Sync(); err != nil {
		f.Close()
		return err
	}
	return f.Close()
}

// SyncDir flushes a folder's entries (a rename) to disk. Some file systems, network shares among
// them, don't support it, and what it protects is only the last few seconds before a power cut, so
// a failure is ignored.
func SyncDir(dir string) {
	if f, err := os.Open(dir); err == nil {
		_ = f.Sync()
		f.Close()
	}
}

// link makes a second name for a file. It is a variable so a test can make it fail the way a disk
// that cannot make links does.
var link = os.Link

// ErrNoLinks is what RenameNoReplace reports on a disk that cannot make hard links.
var ErrNoLinks = errors.New("this disk cannot make hard links")

// RenameNoReplace gives the finished file `part` the name `target`, but only if nothing has that
// name. If something does (a file, a folder, even a broken link) nothing is changed and the error
// is one for which errors.Is(err, fs.ErrExist) is true. `part` is left where it is after a failure,
// for the caller to remove.
//
// A check followed by os.Rename is not enough, because os.Rename replaces what is at the target
// without a word and something else can create the file between the two. Making a hard link fails
// if the name is taken, and the file system decides that in a single step, so that is what is
// done. The temporary name is then removed, leaving the file under its real name only.
//
// There is no fallback for a disk that cannot make links (FAT or exFAT, some network shares). Looking
// once more and then renaming would leave a gap, short but real, in which a file that appeared would
// be replaced without a word, which is the one thing the caller promises never to do. Such a disk is
// refused with ErrNoLinks instead, and nothing is changed. The one place this is used puts a live
// SQLite database on the disk, which needs a local disk in any case, and those can make links.
func RenameNoReplace(part, target string) error {
	err := link(part, target)
	if err == nil {
		_ = os.Remove(part) // the data is safe under its real name: a leftover hidden name would only be a second name for it
		return nil
	}
	if errors.Is(err, fs.ErrExist) {
		return fmt.Errorf("%s already exists: %w", target, fs.ErrExist)
	}
	if cannotLink(err) {
		reason := err
		var linkErr *os.LinkError
		if errors.As(err, &linkErr) {
			reason = linkErr.Err
		}
		return fmt.Errorf("%w: %v", ErrNoLinks, reason)
	}
	return err
}

// cannotLink is true for the failures that mean the disk has no hard links, which differ by file
// system and by system. Anything else (a permission problem, a missing file) is not the disk's fault.
func cannotLink(err error) bool {
	return errors.Is(err, syscall.EPERM) || errors.Is(err, syscall.ENOTSUP) || errors.Is(err, syscall.EOPNOTSUPP) ||
		errors.Is(err, syscall.ENOSYS) || errors.Is(err, syscall.EMLINK)
}

// PartName is the name a file is written under until it is whole.
func PartName(path string) string {
	return filepath.Join(filepath.Dir(path), "."+filepath.Base(path)+".part")
}

// WriteAtomic writes a file so that it is either the old one or the whole new one, never half.
func WriteAtomic(path string, data []byte, mode os.FileMode) error {
	part := PartName(path)
	if err := os.WriteFile(part, data, mode); err != nil {
		os.Remove(part)
		return err
	}
	if err := os.Chmod(part, mode); err != nil { // WriteFile leaves an older file's mode alone
		os.Remove(part)
		return err
	}
	if err := SyncFile(part); err != nil {
		os.Remove(part)
		return err
	}
	if err := os.Rename(part, path); err != nil {
		os.Remove(part)
		return err
	}
	SyncDir(filepath.Dir(path))
	return nil
}

// CopyFile copies one file's bytes. The copy gets the given mode.
func CopyFile(src, dst string, mode os.FileMode) error {
	in, err := os.Open(src)
	if err != nil {
		return err
	}
	defer in.Close()
	out, err := os.OpenFile(dst, os.O_WRONLY|os.O_CREATE|os.O_TRUNC, mode)
	if err != nil {
		return err
	}
	if _, err := io.Copy(out, in); err != nil {
		out.Close()
		return err
	}
	return out.Close()
}

// Exists reports whether something (a file, a folder, even a broken link) is at the path.
//
// It says false only when the system says there is nothing there. When the system cannot say (the
// folder cannot be searched, or a disk or share is misbehaving) it returns the error and not a
// guess, because callers use this as a guard against writing over something, and a wrong "no"
// there would let the rename that follows replace a file that was there.
func Exists(path string) (bool, error) {
	_, err := os.Lstat(path)
	if err == nil {
		return true, nil
	}
	if errors.Is(err, fs.ErrNotExist) {
		return false, nil
	}
	var pathErr *fs.PathError
	if errors.As(err, &pathErr) {
		err = pathErr.Err // "permission denied", not "lstat /long/path: permission denied" twice
	}
	return false, fmt.Errorf("could not check whether %s exists: %w", path, err)
}

// IsDir reports whether the path is a folder (or a link to one).
func IsDir(path string) bool {
	info, err := os.Stat(path)
	return err == nil && info.IsDir()
}
