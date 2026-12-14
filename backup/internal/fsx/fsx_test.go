package fsx

import (
	"os"
	"path/filepath"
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
	if !Exists(file) || !Exists(dir) || !Exists(link) || Exists(filepath.Join(dir, "nope")) {
		t.Error("Exists is wrong")
	}
	if !IsDir(dir) || IsDir(file) || IsDir(link) {
		t.Error("IsDir is wrong")
	}
}
