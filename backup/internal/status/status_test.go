package status

import (
	"encoding/json"
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"reflect"
	"testing"
	"time"
)

var moment = time.Date(2026, 12, 15, 6, 30, 7, 123456789, time.UTC)

func TestAStatusFileReadsBackAsItWasWritten(t *testing.T) {
	dir := t.TempDir()
	verified := time.Date(2026, 12, 13, 6, 35, 0, 0, time.UTC)
	want := Status{
		Finished: moment.Truncate(time.Second),
		OK:       true,
		Backup:   "runlog-20261215-063000.db",
		Rows:     map[string]int64{"activities": 879, "laps": 11204},
		Raw:      &Raw{Copied: 3, Unchanged: 3012},
		Warnings: []string{"a warning"},
		Problems: []string{},
		Verify:   &Verify{Finished: verified, OK: true, Backup: "runlog-20261213-063000.db"},
	}
	if err := Write(dir, want); err != nil {
		t.Fatal(err)
	}
	got, err := Read(dir)
	if err != nil {
		t.Fatal(err)
	}
	want.Schema = Schema
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("got  %+v\nwant %+v", got, want)
	}
}

func TestTheFileHasTheFieldsTheAppReads(t *testing.T) {
	dir := t.TempDir()
	if err := Write(dir, Status{Finished: moment, OK: true, Backup: "runlog-20261215-063000.db"}); err != nil {
		t.Fatal(err)
	}
	data, err := os.ReadFile(filepath.Join(dir, File))
	if err != nil {
		t.Fatal(err)
	}
	var raw map[string]any
	if err := json.Unmarshal(data, &raw); err != nil {
		t.Fatal(err)
	}
	if raw["schema"] != float64(1) || raw["ok"] != true || raw["backup"] != "runlog-20261215-063000.db" {
		t.Fatalf("fields = %v", raw)
	}
	if raw["finished"] != "2026-12-15T06:30:07Z" { // UTC, to the second
		t.Fatalf("finished = %v", raw["finished"])
	}
	// Lists are lists, not null, so the app never has to tell the two apart.
	if w, ok := raw["warnings"].([]any); !ok || len(w) != 0 {
		t.Fatalf("warnings = %#v", raw["warnings"])
	}
	if p, ok := raw["problems"].([]any); !ok || len(p) != 0 {
		t.Fatalf("problems = %#v", raw["problems"])
	}
}

func TestTheFileIsPrivateAndNoHalfWrittenFileIsLeft(t *testing.T) {
	dir := t.TempDir()
	if err := Write(dir, Status{Finished: moment}); err != nil {
		t.Fatal(err)
	}
	if err := Write(dir, Status{Finished: moment.Add(time.Hour)}); err != nil { // overwriting
		t.Fatal(err)
	}
	info, err := os.Stat(filepath.Join(dir, File))
	if err != nil || info.Mode().Perm() != 0o600 {
		t.Fatalf("mode = %v, %v", info.Mode().Perm(), err)
	}
	entries, _ := os.ReadDir(dir)
	if len(entries) != 1 {
		t.Fatalf("the folder holds %d entries", len(entries))
	}
}

func TestAFolderWithNoStatusFileSaysSo(t *testing.T) {
	_, err := Read(t.TempDir())
	if !errors.Is(err, fs.ErrNotExist) {
		t.Fatalf("err = %v", err)
	}
}

func TestAStatusFileThatIsNotJSONIsAnError(t *testing.T) {
	dir := t.TempDir()
	if err := os.WriteFile(filepath.Join(dir, File), []byte("{not json"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := Read(dir); err == nil {
		t.Fatal("garbage was read as a status")
	}
}

func TestAFieldAddedLaterIsIgnoredByAnOlderReader(t *testing.T) {
	dir := t.TempDir()
	body := `{"schema": 1, "finished": "2026-12-15T06:30:07Z", "ok": true, "something_new": {"x": 1}}`
	if err := os.WriteFile(filepath.Join(dir, File), []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
	got, err := Read(dir)
	if err != nil || !got.OK {
		t.Fatalf("got %+v, %v", got, err)
	}
}
