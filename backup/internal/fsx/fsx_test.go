package fsx

import (
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"syscall"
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

// aPartAndATarget makes a finished temporary file, and says where its real name would be.
func aPartAndATarget(t *testing.T) (part, target string) {
	t.Helper()
	dir := t.TempDir()
	target = filepath.Join(dir, "runlog.db")
	part = PartName(target)
	if err := os.WriteFile(part, []byte("the restored database"), 0o600); err != nil {
		t.Fatal(err)
	}
	return part, target
}

func names(t *testing.T, dir string) []string {
	t.Helper()
	entries, err := os.ReadDir(dir)
	if err != nil {
		t.Fatal(err)
	}
	var out []string
	for _, e := range entries {
		out = append(out, e.Name())
	}
	return out
}

func TestRenameNoReplaceGivesTheRealNameWhenItIsFree(t *testing.T) {
	part, target := aPartAndATarget(t)
	if err := RenameNoReplace(part, target); err != nil {
		t.Fatal(err)
	}
	if got, _ := os.ReadFile(target); string(got) != "the restored database" {
		t.Fatalf("target holds %q", got)
	}
	if got := names(t, filepath.Dir(target)); len(got) != 1 || got[0] != "runlog.db" {
		t.Fatalf("the temporary name was left behind: %v", got)
	}
	if info, _ := os.Stat(target); info.Mode().Perm() != 0o600 {
		t.Fatalf("mode = %v", info.Mode())
	}
}

// What is there is never replaced, whatever it is, and it is an ordinary "already exists" error
// that the caller can word for its own reader. The temporary file is left for the caller to remove.
func TestRenameNoReplaceNeverReplacesAnythingThatIsThere(t *testing.T) {
	for what, make := range map[string]func(target string) error{
		"a file":        func(target string) error { return os.WriteFile(target, []byte("theirs"), 0o600) },
		"a folder":      func(target string) error { return os.Mkdir(target, 0o700) },
		"a broken link": func(target string) error { return os.Symlink(filepath.Join(filepath.Dir(target), "nowhere"), target) },
		"an empty file": func(target string) error { return os.WriteFile(target, nil, 0o600) },
	} {
		t.Run(what, func(t *testing.T) {
			part, target := aPartAndATarget(t)
			if err := make(target); err != nil {
				t.Fatal(err)
			}
			err := RenameNoReplace(part, target)
			if !errors.Is(err, fs.ErrExist) {
				t.Fatalf("err = %v, want an error that says it already exists", err)
			}
			if got, _ := os.ReadFile(part); string(got) != "the restored database" {
				t.Fatalf("the temporary file was changed or lost: %q", got)
			}
			if what == "a file" {
				if got, _ := os.ReadFile(target); string(got) != "theirs" {
					t.Fatalf("what was there was replaced: %q", got)
				}
			}
		})
	}
}

// A disk that cannot make links (FAT or exFAT, some network shares) is refused, with an error of its
// own, and nothing is changed: there is no rename to fall back on, because a check followed by a
// rename leaves a gap in which a file that appeared would be replaced without a word.
func TestRenameNoReplaceOnADiskThatCannotMakeLinksRefusesAndChangesNothing(t *testing.T) {
	old := link
	t.Cleanup(func() { link = old })

	for name, errno := range map[string]syscall.Errno{
		"not permitted": syscall.EPERM, "not supported": syscall.ENOTSUP, "operation not supported": syscall.EOPNOTSUPP,
		"no such call": syscall.ENOSYS, "too many links": syscall.EMLINK,
	} {
		link = func(oldname, newname string) error {
			return &os.LinkError{Op: "link", Old: oldname, New: newname, Err: errno}
		}
		for taken, setup := range map[string]func(target string){
			"the name is free":  func(string) {},
			"the name is taken": func(target string) { os.WriteFile(target, []byte("theirs"), 0o600) },
		} {
			t.Run(name+", "+taken, func(t *testing.T) {
				part, target := aPartAndATarget(t)
				setup(target)
				err := RenameNoReplace(part, target)
				if !errors.Is(err, ErrNoLinks) || errors.Is(err, fs.ErrExist) {
					t.Fatalf("err = %v, want ErrNoLinks", err)
				}
				if !strings.Contains(err.Error(), errno.Error()) {
					t.Errorf("the reason (%v) is missing from: %v", errno, err)
				}
				if got, _ := os.ReadFile(part); string(got) != "the restored database" {
					t.Fatalf("the temporary file was changed or lost: %q", got)
				}
				got, readErr := os.ReadFile(target)
				switch {
				case taken == "the name is free" && readErr == nil:
					t.Fatalf("the name was given anyway: %q", got)
				case taken == "the name is taken" && string(got) != "theirs":
					t.Fatalf("what was there was replaced: %q", got)
				}
			})
		}
	}
}

// Only the failures that mean "no links here" get that error. The rest (a permission problem, say)
// are passed on as they are, so they are not blamed on the disk.
func TestRenameNoReplacePassesOtherLinkFailuresOn(t *testing.T) {
	old := link
	t.Cleanup(func() { link = old })
	link = func(oldname, newname string) error {
		return &os.LinkError{Op: "link", Old: oldname, New: newname, Err: syscall.EACCES}
	}
	part, target := aPartAndATarget(t)
	err := RenameNoReplace(part, target)
	if err == nil || errors.Is(err, ErrNoLinks) || errors.Is(err, fs.ErrExist) || !errors.Is(err, fs.ErrPermission) {
		t.Fatalf("err = %v", err)
	}
	if _, statErr := os.Stat(target); statErr == nil {
		t.Fatal("the name was given anyway")
	}
}

func TestRenameNoReplaceWithATemporaryFileThatIsNotThereIsAnError(t *testing.T) {
	_, target := aPartAndATarget(t)
	err := RenameNoReplace(filepath.Join(filepath.Dir(target), "nothing"), target)
	if err == nil || errors.Is(err, fs.ErrExist) {
		t.Fatalf("err = %v", err)
	}
}
