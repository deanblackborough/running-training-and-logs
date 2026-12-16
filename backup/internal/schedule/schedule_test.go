package schedule

import (
	"context"
	"fmt"
	"strings"
	"testing"
	"time"
	_ "time/tzdata" // so the zone tests do not depend on the computer having zone files

	"github.com/deanblackborough/running-training-and-logs/backup/internal/status"
)

func at(h, m int) At { return At{Hour: h, Minute: m} }

func day(d, h, m int) time.Time { return time.Date(2026, 12, d, h, m, 0, 0, time.UTC) }

func TestParse(t *testing.T) {
	for text, want := range map[string]struct {
		at At
		on bool
	}{
		"":        {at(6, 30), true}, // blank is the default
		"  ":      {at(6, 30), true},
		"06:30":   {at(6, 30), true},
		"6:05":    {at(6, 5), true},
		" 23:59 ": {at(23, 59), true},
		"00:00":   {at(0, 0), true},
		"off":     {At{}, false},
		"OFF":     {At{}, false},
		" Never ": {At{}, false},
		"no":      {At{}, false},
		"none":    {At{}, false},
	} {
		got, on, err := Parse(text, at(6, 30))
		if err != nil || got != want.at || on != want.on {
			t.Errorf("Parse(%q) = %v, %v, %v; want %v, %v", text, got, on, err, want.at, want.on)
		}
	}
	for _, text := range []string{"24:00", "06:60", "6", "0630", "06:5", "-1:00", "noon", "06:30pm", "1:2:3"} {
		if _, _, err := Parse(text, at(6, 30)); err == nil || !strings.Contains(err.Error(), "must look like 06:30") {
			t.Errorf("Parse(%q) should be refused, got %v", text, err)
		}
	}
}

func TestPreviousAndNextSlot(t *testing.T) {
	a := at(6, 30)
	for _, c := range []struct {
		now, previous, next time.Time
	}{
		{day(15, 10, 0), day(15, 6, 30), day(16, 6, 30)},
		{day(15, 5, 0), day(14, 6, 30), day(15, 6, 30)},
		{day(15, 6, 30), day(15, 6, 30), day(16, 6, 30)}, // exactly on the slot: it has started
		{day(15, 6, 29), day(14, 6, 30), day(15, 6, 30)},
		{day(15, 0, 0), day(14, 6, 30), day(15, 6, 30)},
		{day(31, 23, 59), day(31, 6, 30), time.Date(2027, 1, 1, 6, 30, 0, 0, time.UTC)}, // a new year
	} {
		if got := a.Previous(c.now); !got.Equal(c.previous) {
			t.Errorf("Previous(%v) = %v, want %v", c.now, got, c.previous)
		}
		if got := a.Next(c.now); !got.Equal(c.next) {
			t.Errorf("Next(%v) = %v, want %v", c.now, got, c.next)
		}
	}
}

func TestTheSlotFollowsTheClockOnTheWallAcrossDaylightSaving(t *testing.T) {
	london, err := time.LoadLocation("Europe/London")
	if err != nil {
		t.Fatal(err)
	}
	// Clocks went forward at 01:00 on Sunday 28 March 2027. 06:30 is 06:30 on both sides of it.
	saturday := time.Date(2027, 3, 27, 7, 0, 0, 0, london) // GMT
	next := at(6, 30).Next(saturday)
	if next.Hour() != 6 || next.Minute() != 30 || next.Day() != 28 {
		t.Fatalf("next = %v", next)
	}
	if got := next.Sub(saturday); got != 23*time.Hour+30*time.Minute-time.Hour {
		t.Fatalf("the gap was %v: one hour shorter than a day, because the clocks went forward", got)
	}
	if prev := at(6, 30).Previous(next.Add(time.Minute)); !prev.Equal(next) {
		t.Fatalf("previous = %v", prev)
	}
}

func finished(when time.Time, ok bool) *status.Status {
	return &status.Status{Schema: status.Schema, Finished: when, OK: ok, Backup: "runlog-x.db"}
}

func TestDue(t *testing.T) {
	a := at(6, 30)
	now := day(15, 10, 0)
	next := day(16, 6, 30)
	for name, c := range map[string]struct {
		st   *status.Status
		want time.Time
	}{
		"never run":                           {nil, now},
		"ran after this morning's slot":       {finished(day(15, 6, 31), true), next},
		"ran exactly at the slot":             {finished(day(15, 6, 30), true), next},
		"missed this morning's slot":          {finished(day(14, 6, 31), true), now},
		"off for a week":                      {finished(day(8, 6, 31), true), now},
		"failed this morning: try in an hour": {finished(day(15, 6, 31), false), day(15, 7, 31)},
		"failed 9 hours ago: it is overdue":   {finished(day(15, 1, 0), false), now}, // before the slot, so missed
		"failed in the last minutes":          {finished(day(15, 9, 59), false), day(15, 10, 59)},
		"warnings are not failures":           {&status.Status{Finished: day(15, 6, 31), OK: true, Warnings: []string{"x"}}, next},
	} {
		if got := Due(now, a, c.st); !got.Equal(c.want) {
			t.Errorf("%s: Due = %v, want %v", name, got, c.want)
		}
	}
	// A failure just before the next slot is retried at that slot, not an hour after it.
	late := day(16, 6, 0)
	if got := Due(late, a, finished(day(16, 5, 59), false)); !got.Equal(day(16, 6, 30)) {
		t.Errorf("a failure at 05:59 is retried at 06:30, got %v", got)
	}
}

// ---------------------------------------------------------------- the loop, on a fake clock

type harness struct {
	t      *testing.T
	now    time.Time
	start  time.Time
	cancel context.CancelFunc
	ctx    context.Context
	dests  []string

	runs, verifies []time.Time
	logs           []string
	sleeps         int
	longestSleep   time.Duration

	runOK    func(n int) bool      // whether the nth run (from 1) succeeds; default always
	verifyOK func(n int) bool      // likewise for verifies
	writes   bool                  // when false, Run writes no status.json
	onSleep  func(h *harness)      // runs before the clock moves
	stop     func(h *harness) bool // checked after the clock moves
	at       At
	on       bool
}

func newHarness(t *testing.T, start time.Time, dests ...string) *harness {
	t.Helper()
	h := &harness{t: t, now: start, start: start, writes: true, at: at(6, 30), on: true, dests: dests}
	if len(dests) == 0 {
		h.dests = []string{t.TempDir()}
	}
	h.ctx, h.cancel = context.WithCancel(context.Background())
	t.Cleanup(h.cancel)
	return h
}

func (h *harness) config() Config {
	return Config{
		At: h.at, On: h.on, Dests: h.dests,
		Now: func() time.Time { return h.now },
		Sleep: func(ctx context.Context, d time.Duration) error {
			if err := ctx.Err(); err != nil {
				return err
			}
			h.sleeps++
			h.longestSleep = max(h.longestSleep, d)
			if h.onSleep != nil {
				h.onSleep(h)
			}
			h.now = h.now.Add(d)
			if h.now.Sub(h.start) > 90*24*time.Hour {
				h.t.Fatal("the loop is still going after 90 simulated days")
			}
			if h.stop != nil && h.stop(h) {
				h.cancel()
				return ctx.Err()
			}
			return nil
		},
		Run: func() {
			h.runs = append(h.runs, h.now)
			if len(h.runs) > 1000 {
				h.t.Fatal("1000 runs: the loop is running without waiting")
			}
			ok := h.runOK == nil || h.runOK(len(h.runs))
			if !h.writes {
				return
			}
			for _, dest := range h.dests {
				previous, _ := status.Read(dest)
				st := status.Status{Schema: status.Schema, Finished: h.now, OK: ok, Backup: "runlog-x.db", Verify: previous.Verify}
				if !ok {
					st.Backup = ""
					st.Problems = []string{"made to fail"}
				}
				if err := status.Write(dest, st); err != nil {
					h.t.Fatal(err)
				}
			}
		},
		Verify: func(dest string) {
			h.verifies = append(h.verifies, h.now)
			st, err := status.Read(dest)
			if err != nil {
				h.t.Fatal(err)
			}
			st.Verify = &status.Verify{Finished: h.now, OK: h.verifyOK == nil || h.verifyOK(len(h.verifies)), Backup: st.Backup}
			if err := status.Write(dest, st); err != nil {
				h.t.Fatal(err)
			}
		},
		Logf: func(format string, args ...any) { h.logs = append(h.logs, fmt.Sprintf(format, args...)) },
	}
}

func (h *harness) loop() { Loop(h.ctx, h.config()) }

func (h *harness) stopAfterRuns(n int) { h.stop = func(h *harness) bool { return len(h.runs) >= n } }

func (h *harness) seedStatus(finished time.Time, ok bool) {
	h.t.Helper()
	st := status.Status{Schema: status.Schema, Finished: finished, OK: ok, Backup: "runlog-x.db"}
	if err := status.Write(h.dests[0], st); err != nil {
		h.t.Fatal(err)
	}
}

func times(ts []time.Time) string {
	var out []string
	for _, t := range ts {
		out = append(out, t.Format("Jan 2 15:04"))
	}
	return strings.Join(out, ", ")
}

func TestANewInstallBacksUpAtOnceThenEveryDayAtTheTime(t *testing.T) {
	h := newHarness(t, day(15, 14, 0))
	h.stopAfterRuns(4)
	h.loop()
	if got, want := times(h.runs), "Dec 15 14:00, Dec 16 06:30, Dec 17 06:30, Dec 18 06:30"; got != want {
		t.Fatalf("runs: %s\nwant:  %s", got, want)
	}
	if len(h.logs) == 0 || !strings.Contains(h.logs[0], "Next backup: Wed 2026-12-16 06:30") {
		t.Fatalf("logs: %v", h.logs)
	}
}

func TestARestartTheSameDayDoesNotBackUpAgain(t *testing.T) {
	h := newHarness(t, day(15, 10, 0))
	h.seedStatus(day(15, 6, 31), true)
	h.stopAfterRuns(1)
	h.loop()
	if got, want := times(h.runs), "Dec 16 06:30"; got != want {
		t.Fatalf("runs: %s, want %s", got, want)
	}
}

func TestAfterDowntimeItBacksUpOnceAtOnceAndNotOncePerMissedDay(t *testing.T) {
	h := newHarness(t, day(15, 10, 0))
	h.seedStatus(day(8, 6, 31), true) // off for a week
	h.stopAfterRuns(2)
	h.loop()
	if got, want := times(h.runs), "Dec 15 10:00, Dec 16 06:30"; got != want {
		t.Fatalf("runs: %s, want %s", got, want)
	}
}

func TestAFailedRunIsTriedAgainAnHourLaterUntilItWorks(t *testing.T) {
	h := newHarness(t, day(15, 6, 30))
	h.runOK = func(n int) bool { return n >= 3 } // the first two fail
	h.stopAfterRuns(4)
	h.loop()
	if got, want := times(h.runs), "Dec 15 06:30, Dec 15 07:30, Dec 15 08:30, Dec 16 06:30"; got != want {
		t.Fatalf("runs: %s\nwant:  %s", got, want)
	}
}

func TestAFailureNearTheNextSlotIsTriedAtTheSlotNotAnHourAfterIt(t *testing.T) {
	h := newHarness(t, day(15, 5, 45)) // never run, so it runs now, and fails
	h.runOK = func(n int) bool { return n >= 2 }
	h.stopAfterRuns(2)
	h.loop()
	if got, want := times(h.runs), "Dec 15 05:45, Dec 15 06:30"; got != want {
		t.Fatalf("runs: %s, want %s", got, want)
	}
}

func TestARunThatCannotRecordItselfIsNotRepeatedMoreThanOncePerHour(t *testing.T) {
	h := newHarness(t, day(15, 6, 30))
	h.writes = false // a read-only destination: no status.json ever appears
	h.stopAfterRuns(4)
	h.loop()
	for i := 1; i < len(h.runs); i++ {
		if gap := h.runs[i].Sub(h.runs[i-1]); gap < RetryAfterFailure {
			t.Fatalf("runs %d and %d were only %v apart: %s", i, i+1, gap, times(h.runs))
		}
	}
}

// status.json keeps whole seconds and the loop's clock does not, so the time a run recorded can be
// up to a second earlier than the time the loop started it. A run that did record itself must not
// look as if it had not, or the one-hour wait for runs that leave no record is applied to a
// healthy destination, and the next slot is pushed back when it is less than an hour away. The
// other tests start on a whole second, where this makes no difference.
func TestARunThatRecordedItselfIsRecognisedWhateverPartOfASecondItStartedAt(t *testing.T) {
	for _, offset := range []time.Duration{0, time.Millisecond, 300 * time.Millisecond, 999 * time.Millisecond} {
		for name, firstRunOK := range map[string]bool{"the first run fails": false, "the first run works": true} {
			t.Run(fmt.Sprintf("%s, started %v into the second", name, offset), func(t *testing.T) {
				h := newHarness(t, day(15, 5, 45).Add(offset)) // never run, so it runs at once
				h.runOK = func(n int) bool { return n > 1 || firstRunOK }
				h.stopAfterRuns(2)
				h.loop()
				if len(h.runs) != 2 || !h.runs[1].Equal(day(15, 6, 30)) {
					t.Fatalf("runs: %s, want the second at 06:30 on the dot (the slot is 45 minutes away, "+
						"and a failure is retried at the slot when that is sooner than an hour)", times(h.runs))
				}
			})
		}
	}
}

// The check that the narrowing above must not weaken: a run that leaves no record is still not
// repeated for an hour, whether the destination has no status at all or only an old one, and
// whatever part of a second the run started at.
func TestARunThatCannotRecordItselfIsStillWaitedOutWhateverPartOfASecondItStartedAt(t *testing.T) {
	for _, offset := range []time.Duration{0, 300 * time.Millisecond, 999 * time.Millisecond} {
		for name, oldStatus := range map[string]bool{"no status": false, "an old status": true} {
			t.Run(fmt.Sprintf("%s, started %v into the second", name, offset), func(t *testing.T) {
				h := newHarness(t, day(15, 6, 30).Add(offset))
				if oldStatus {
					h.seedStatus(day(14, 6, 31), true) // yesterday's: missed this morning's slot, so it runs now
				}
				h.writes = false
				h.stopAfterRuns(4)
				h.loop()
				if len(h.runs) < 4 {
					t.Fatalf("runs: %s", times(h.runs))
				}
				for i := 1; i < len(h.runs); i++ {
					if gap := h.runs[i].Sub(h.runs[i-1]); gap < RetryAfterFailure {
						t.Fatalf("runs %d and %d were only %v apart: %s", i, i+1, gap, times(h.runs))
					}
				}
			})
		}
	}
}

func TestABackupMadeByHandCountsAndTheScheduledOneIsSkipped(t *testing.T) {
	h := newHarness(t, day(15, 7, 0))
	h.seedStatus(day(15, 6, 31), true)
	h.onSleep = func(h *harness) {
		// While it waits, someone runs `docker compose run --rm backup run` at 20:00.
		if h.now.Equal(day(15, 20, 0)) {
			h.seedStatus(day(15, 20, 0), true)
		}
	}
	h.stop = func(h *harness) bool { return h.now.After(day(16, 12, 0)) }
	h.loop()
	// 06:30 tomorrow: the status says it ran at 20:00 today, which is after the previous slot, so
	// the next slot is the one after that.
	if len(h.runs) != 1 || !h.runs[0].Equal(day(16, 6, 30)) {
		t.Fatalf("runs: %s", times(h.runs))
	}
}

func TestADestinationThatIsBehindMakesEveryDestinationRun(t *testing.T) {
	good, behind := t.TempDir(), t.TempDir()
	h := newHarness(t, day(15, 10, 0), good, behind)
	st := status.Status{Schema: status.Schema, Finished: day(15, 6, 31), OK: true, Backup: "runlog-x.db"}
	if err := status.Write(good, st); err != nil { // up to date; the other has never run
		t.Fatal(err)
	}
	h.stopAfterRuns(1)
	h.loop()
	if got, want := times(h.runs), "Dec 15 10:00"; got != want {
		t.Fatalf("runs: %s, want %s", got, want)
	}
}

func TestTheNewestBackupIsRestoredOnTheFirstRunAndThenOnceAWeek(t *testing.T) {
	h := newHarness(t, day(15, 6, 30))
	h.stopAfterRuns(16)
	h.loop()
	if got, want := times(h.verifies), "Dec 15 06:30, Dec 22 06:30, Dec 29 06:30"; got != want {
		t.Fatalf("verifies: %s\nwant:     %s", got, want)
	}
}

func TestAFailedVerifyIsRepeatedAtTheNextRunNotAWeekLater(t *testing.T) {
	h := newHarness(t, day(15, 6, 30))
	h.verifyOK = func(n int) bool { return n >= 3 }
	h.stopAfterRuns(4)
	h.loop()
	if got, want := times(h.verifies), "Dec 15 06:30, Dec 16 06:30, Dec 17 06:30"; got != want {
		t.Fatalf("verifies: %s\nwant:     %s", got, want)
	}
}

func TestNothingIsVerifiedWhenTheRunFailed(t *testing.T) {
	h := newHarness(t, day(15, 6, 30))
	h.runOK = func(int) bool { return false }
	h.stopAfterRuns(2)
	h.loop()
	if len(h.verifies) != 0 {
		t.Fatalf("verified after a failed run: %s", times(h.verifies))
	}
}

func TestItNeverSleepsLongerThanAMinute(t *testing.T) {
	h := newHarness(t, day(15, 6, 30))
	h.stopAfterRuns(2)
	h.loop()
	if h.longestSleep > time.Minute {
		t.Fatalf("slept %v in one go", h.longestSleep)
	}
	if h.sleeps < 24*60-5 {
		t.Fatalf("only %d sleeps in a day: it is not watching the clock", h.sleeps)
	}
}

func TestOffMeansItWaitsAndNeverBacksUp(t *testing.T) {
	h := newHarness(t, day(15, 6, 30))
	h.on = false
	done := make(chan struct{})
	go func() { h.loop(); close(done) }()
	select {
	case <-done:
		t.Fatal("it returned while still running")
	case <-time.After(50 * time.Millisecond):
	}
	h.cancel()
	select {
	case <-done:
	case <-time.After(2 * time.Second):
		t.Fatal("it did not stop when asked to")
	}
	if len(h.runs) != 0 || h.sleeps != 0 {
		t.Fatalf("runs %d, sleeps %d", len(h.runs), h.sleeps)
	}
	if len(h.logs) != 1 || !strings.Contains(h.logs[0], "off") {
		t.Fatalf("logs: %v", h.logs)
	}
}

func TestItStopsWhenCancelledAndDoesNotRunAfterwards(t *testing.T) {
	h := newHarness(t, day(15, 14, 0))
	h.seedStatus(day(15, 6, 31), true)
	h.stop = func(h *harness) bool { return h.sleeps >= 10 }
	h.loop()
	if len(h.runs) != 0 {
		t.Fatalf("runs: %s", times(h.runs))
	}
	// And started already cancelled, it does not even look.
	h2 := newHarness(t, day(15, 14, 0))
	h2.cancel()
	h2.loop()
	if len(h2.runs) != 0 || h2.sleeps != 0 {
		t.Fatalf("a cancelled loop ran: runs %d, sleeps %d", len(h2.runs), h2.sleeps)
	}
}

func TestTheSleepHelperStopsWhenCancelledAndOtherwiseWaits(t *testing.T) {
	if err := Sleep(context.Background(), 5*time.Millisecond); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	started := time.Now()
	if err := Sleep(ctx, time.Hour); err == nil || time.Since(started) > time.Second {
		t.Fatalf("a cancelled sleep: %v after %v", err, time.Since(started))
	}
}
