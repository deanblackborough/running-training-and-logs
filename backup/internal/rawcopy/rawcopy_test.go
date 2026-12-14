package rawcopy

import (
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"

	"github.com/deanblackborough/running-training-and-logs/backup/internal/testutil"
)

var base = time.Date(2026, 11, 1, 8, 0, 0, 0, time.UTC)

// makeRaw writes five made-up files in a few folders, like data/raw/.
func makeRaw(t *testing.T, root string) {
	t.Helper()
	for i, rel := range []string{
		"activities/101.json", "activities/102.json", "fit/101.fit", "fit/sub/102.fit", "profile.json",
	} {
		testutil.WriteFile(t, filepath.Join(root, rel), "content of "+rel, base.Add(time.Duration(i)*time.Minute))
	}
}

func TestTheFirstCopyBringsEveryFileAcrossInItsFolders(t *testing.T) {
	src, dst := filepath.Join(t.TempDir(), "raw"), filepath.Join(t.TempDir(), "copy")
	makeRaw(t, src)
	r := Copy(src, dst)
	if r.Copied != 5 || r.Unchanged != 0 || r.Failures != 0 {
		t.Fatalf("result = %+v", r)
	}
	if !reflect.DeepEqual(testutil.Tree(t, dst), testutil.Tree(t, src)) {
		t.Fatal("the copy differs from the original")
	}
	info, _ := os.Stat(filepath.Join(dst, "fit", "sub", "102.fit"))
	if !info.ModTime().Equal(base.Add(3 * time.Minute)) {
		t.Fatalf("the copy's time is %v: it must keep the original's, which is how the next copy tells they match", info.ModTime())
	}
	if r.BytesCopied == 0 {
		t.Fatal("no bytes counted")
	}
}

func TestCopyingAgainCopiesNothing(t *testing.T) {
	src, dst := filepath.Join(t.TempDir(), "raw"), filepath.Join(t.TempDir(), "copy")
	makeRaw(t, src)
	Copy(src, dst)
	r := Copy(src, dst)
	if r.Copied != 0 || r.Unchanged != 5 {
		t.Fatalf("result = %+v", r)
	}
}

func TestOnlyANewFileIsCopied(t *testing.T) {
	src, dst := filepath.Join(t.TempDir(), "raw"), filepath.Join(t.TempDir(), "copy")
	makeRaw(t, src)
	Copy(src, dst)
	testutil.WriteFile(t, filepath.Join(src, "activities", "103.json"), "new", base.Add(time.Hour))
	r := Copy(src, dst)
	if r.Copied != 1 || r.Unchanged != 5 {
		t.Fatalf("result = %+v", r)
	}
	if got := testutil.Tree(t, dst)["activities/103.json"]; got != "new" {
		t.Fatalf("copied %q", got)
	}
}

func TestAChangedFileIsCopiedAgainWhetherItsSizeOrOnlyItsTimeChanged(t *testing.T) {
	src, dst := filepath.Join(t.TempDir(), "raw"), filepath.Join(t.TempDir(), "copy")
	makeRaw(t, src)
	Copy(src, dst)
	// A different size, the same time.
	testutil.WriteFile(t, filepath.Join(src, "profile.json"), "a longer content than before", base.Add(4*time.Minute))
	// The same size, a different time.
	same := "content of activities/101.json"
	testutil.WriteFile(t, filepath.Join(src, "activities", "101.json"), strings.ToUpper(same), base.Add(time.Hour))
	r := Copy(src, dst)
	if r.Copied != 2 || r.Unchanged != 3 {
		t.Fatalf("result = %+v", r)
	}
	tree := testutil.Tree(t, dst)
	if tree["profile.json"] != "a longer content than before" || tree["activities/101.json"] != strings.ToUpper(same) {
		t.Fatalf("the changes did not arrive: %v", tree)
	}
}

func TestATimeAFewSecondsOffCountsAsTheSameFile(t *testing.T) {
	src, dst := filepath.Join(t.TempDir(), "raw"), filepath.Join(t.TempDir(), "copy")
	makeRaw(t, src)
	Copy(src, dst)
	// Some shares keep times to the nearest two seconds.
	target := filepath.Join(dst, "profile.json")
	skewed := base.Add(4 * time.Minute).Add(1500 * time.Millisecond)
	if err := os.Chtimes(target, skewed, skewed); err != nil {
		t.Fatal(err)
	}
	if r := Copy(src, dst); r.Copied != 0 || r.Unchanged != 5 {
		t.Fatalf("a 1.5 s difference caused a copy: %+v", r)
	}
	skewed = base.Add(4 * time.Minute).Add(5 * time.Second)
	if err := os.Chtimes(target, skewed, skewed); err != nil {
		t.Fatal(err)
	}
	if r := Copy(src, dst); r.Copied != 1 {
		t.Fatalf("a 5 s difference was not copied: %+v", r)
	}
}

func TestNothingIsEverDeletedFromTheCopy(t *testing.T) {
	src, dst := filepath.Join(t.TempDir(), "raw"), filepath.Join(t.TempDir(), "copy")
	makeRaw(t, src)
	Copy(src, dst)
	if err := os.Remove(filepath.Join(src, "fit", "101.fit")); err != nil {
		t.Fatal(err)
	}
	r := Copy(src, dst)
	if r.Copied != 0 || r.Failures != 0 {
		t.Fatalf("result = %+v", r)
	}
	if _, err := os.Stat(filepath.Join(dst, "fit", "101.fit")); err != nil {
		t.Fatal("a file lost from the source was lost from the copy too")
	}
}

func TestASourceThatIsNotThereCopiesNothingAndMakesNoFolder(t *testing.T) {
	dst := filepath.Join(t.TempDir(), "copy")
	r := Copy(filepath.Join(t.TempDir(), "no-raw"), dst)
	if !reflect.DeepEqual(r, Result{}) {
		t.Fatalf("result = %+v", r)
	}
	if _, err := os.Stat(dst); err == nil {
		t.Fatal("a folder was made for nothing")
	}
}

func TestAFileThatGoesWhileItIsBeingLookedAtIsNotAFailure(t *testing.T) {
	var r Result
	dst := t.TempDir()
	copyOne(&r, filepath.Join(t.TempDir(), "gone.json"), filepath.Join(dst, "gone.json"), "gone.json")
	if r.Failures != 0 || r.Copied != 0 {
		t.Fatalf("result = %+v", r)
	}
}

func TestSymbolicLinksAreNotFollowed(t *testing.T) {
	src, dst := filepath.Join(t.TempDir(), "raw"), filepath.Join(t.TempDir(), "copy")
	makeRaw(t, src)
	outside := t.TempDir()
	testutil.WriteFile(t, filepath.Join(outside, "secret.txt"), "not raw data", base)
	if err := os.Symlink(outside, filepath.Join(src, "linked-folder")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join(outside, "secret.txt"), filepath.Join(src, "linked-file")); err != nil {
		t.Fatal(err)
	}
	r := Copy(src, dst)
	if r.Copied != 5 {
		t.Fatalf("result = %+v", r)
	}
	for rel := range testutil.Tree(t, dst) {
		if strings.Contains(rel, "secret") || strings.Contains(rel, "linked") {
			t.Fatalf("followed a link: %s", rel)
		}
	}
}

func TestACopyLeavesNoHalfWrittenFilesAndAnOlderCopySurvivesAFailure(t *testing.T) {
	testutil.SkipIfRoot(t)
	src, dst := filepath.Join(t.TempDir(), "raw"), filepath.Join(t.TempDir(), "copy")
	makeRaw(t, src)
	Copy(src, dst)
	// The source changes, but the copy's folder can no longer be written.
	testutil.WriteFile(t, filepath.Join(src, "activities", "101.json"), "CHANGED CONTENT", base.Add(time.Hour))
	folder := filepath.Join(dst, "activities")
	if err := os.Chmod(folder, 0o500); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.Chmod(folder, 0o700) })

	r := Copy(src, dst)
	if r.Failures != 1 || len(r.Failed) != 1 || !strings.Contains(r.Failed[0], "activities/101.json") ||
		!strings.Contains(r.Failed[0], "permission denied") {
		t.Fatalf("result = %+v", r)
	}
	if got := testutil.Tree(t, dst)["activities/101.json"]; got != "content of activities/101.json" {
		t.Fatalf("the older copy did not survive: %q", got)
	}
	for rel := range testutil.Tree(t, dst) {
		if strings.HasSuffix(rel, ".part") {
			t.Fatalf("a half-written file was left: %s", rel)
		}
	}
}

func TestACopyFolderThatCannotBeWrittenListsTheFirstFailuresAndStops(t *testing.T) {
	testutil.SkipIfRoot(t)
	src, dst := filepath.Join(t.TempDir(), "raw"), filepath.Join(t.TempDir(), "copy")
	for i := 0; i < 40; i++ {
		testutil.WriteFile(t, filepath.Join(src, fmt.Sprintf("f%02d.json", i)), "x", base)
	}
	if err := os.Mkdir(dst, 0o500); err != nil { // like a disk that is not connected
		t.Fatal(err)
	}
	t.Cleanup(func() { os.Chmod(dst, 0o700) })

	r := Copy(src, dst)
	if r.Failures != MostFailures || !r.StoppedEarly || r.Copied != 0 {
		t.Fatalf("result = %+v", r)
	}
	if len(r.Failed) != 5 {
		t.Fatalf("described %d failures, want the first 5", len(r.Failed))
	}
}

func TestAFolderThatCannotBeReadIsAFailureAndTheRestIsStillCopied(t *testing.T) {
	testutil.SkipIfRoot(t)
	src, dst := filepath.Join(t.TempDir(), "raw"), filepath.Join(t.TempDir(), "copy")
	makeRaw(t, src)
	locked := filepath.Join(src, "fit", "sub")
	if err := os.Chmod(locked, 0o000); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.Chmod(locked, 0o700) })

	r := Copy(src, dst)
	if r.Failures != 1 || r.Copied != 4 {
		t.Fatalf("result = %+v", r)
	}
	if !strings.Contains(r.Failed[0], filepath.Join("fit", "sub")) {
		t.Fatalf("failure = %v", r.Failed)
	}
}
