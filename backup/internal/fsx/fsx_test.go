package fsx

import (
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestWriteAtomicWritesTheWholeFileWithTheModeAndLeavesNoPart(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "status.json")
	if err := WriteAtomic(path, []byte("one"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := WriteAtomic(path, []byte("two"), 0o600); err != nil { // replacing
		t.Fatal(err)
	}
	if data, _ := os.ReadFile(path); string(data) != "two" {
		t.Fatalf("content = %q", data)
	}
	info, _ := os.Stat(path)
	if info.Mode().Perm() != 0o600 {
		t.Fatalf("mode = %o", info.Mode().Perm())
	}
	if entries, _ := os.ReadDir(dir); len(entries) != 1 {
		t.Fatalf("the folder holds %d entries", len(entries))
	}
}

func TestWriteAtomicFixesAnOlderFilesLooseMode(t *testing.T) {
	path := filepath.Join(t.TempDir(), "x")
	if err := os.WriteFile(path, []byte("old"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := WriteAtomic(path, []byte("new"), 0o600); err != nil {
		t.Fatal(err)
	}
	info, _ := os.Stat(path)
	if info.Mode().Perm() != 0o600 {
		t.Fatalf("mode = %o", info.Mode().Perm())
	}
}

func TestAFailedWriteLeavesTheOldFileAndNoPart(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "x")
	if err := os.WriteFile(path, []byte("old"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(filepath.Join(dir, ".x.part"), 0o700); err != nil { // in the way: it cannot be written
		t.Fatal(err)
	}
	if err := WriteAtomic(path, []byte("new"), 0o600); err == nil {
		t.Fatal("expected a failure")
	}
	if data, _ := os.ReadFile(path); string(data) != "old" {
		t.Fatalf("the old file was lost: %q", data)
	}
}

func TestCopyFileCopiesBytesWithTheGivenMode(t *testing.T) {
	dir := t.TempDir()
	src, dst := filepath.Join(dir, "a"), filepath.Join(dir, "b")
	if err := os.WriteFile(src, []byte("bytes"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := CopyFile(src, dst, 0o600); err != nil {
		t.Fatal(err)
	}
	if data, _ := os.ReadFile(dst); string(data) != "bytes" {
		t.Fatalf("content = %q", data)
	}
	if info, _ := os.Stat(dst); info.Mode().Perm() != 0o600 {
		// a umask can only remove bits, so 0600 stays 0600
		t.Fatalf("mode = %o", info.Mode().Perm())
	}
	if err := CopyFile(filepath.Join(dir, "missing"), filepath.Join(dir, "c"), 0o600); err == nil {
		t.Fatal("copied a file that is not there")
	}
}

func TestExistsAndIsDir(t *testing.T) {
	dir := t.TempDir()
	file := filepath.Join(dir, "f")
	os.WriteFile(file, nil, 0o600)
	link := filepath.Join(dir, "broken")
	os.Symlink(filepath.Join(dir, "nowhere"), link)
	for what, path := range map[string]string{"a file": file, "a folder": dir, "a broken link": link} {
		if got, err := Exists(path); !got || err != nil {
			t.Errorf("%s: Exists = %v, %v", what, got, err)
		}
	}
	if got, err := Exists(filepath.Join(dir, "nope")); got || err != nil {
		t.Errorf("a file that is not there: Exists = %v, %v (that is a plain no, not an error)", got, err)
	}
	if !IsDir(dir) || IsDir(file) || IsDir(link) {
		t.Error("IsDir is wrong")
	}
}

// When the system cannot say whether something is there, Exists does not say "no": it returns the
// error, naming the path and the reason, and it never says yes either.
func TestExistsReportsWhyItCannotTellInsteadOfSayingNo(t *testing.T) {
	dir := t.TempDir()
	file := filepath.Join(dir, "f")
	os.WriteFile(file, nil, 0o600)

	t.Run("below a file that is not a folder", func(t *testing.T) {
		path := filepath.Join(file, "child")
		got, err := Exists(path)
		if got || err == nil || !strings.Contains(err.Error(), "could not check whether "+path+" exists") ||
			!strings.Contains(err.Error(), "not a directory") {
			t.Errorf("Exists = %v, %v", got, err)
		}
		if strings.Count(err.Error(), path) != 1 {
			t.Errorf("the path should be named once, not twice: %v", err)
		}
	})

	t.Run("in a folder that cannot be searched", func(t *testing.T) {
		if os.Geteuid() == 0 {
			t.Skip("running as root, which ignores file permissions")
		}
		locked := filepath.Join(dir, "locked")
		os.Mkdir(locked, 0o700)
		inside := filepath.Join(locked, "runlog.db")
		os.WriteFile(inside, nil, 0o600) // it IS there
		os.Chmod(locked, 0o000)
		t.Cleanup(func() { os.Chmod(locked, 0o700) })
		got, err := Exists(inside)
		if got || err == nil || !strings.Contains(err.Error(), "permission denied") {
			t.Errorf("Exists = %v, %v", got, err)
		}
		if !errors.Is(err, fs.ErrPermission) {
			t.Errorf("the reason should still be reachable with errors.Is: %v", err)
		}
	})
}
