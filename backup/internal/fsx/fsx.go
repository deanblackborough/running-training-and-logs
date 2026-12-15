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
