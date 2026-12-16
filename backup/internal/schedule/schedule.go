// Package schedule decides when backups happen: once a day at a set time, caught up after
// downtime, tried again soon after a failure, with a restore check once a week.
//
// It does not make a backup itself. It is given what to call, and a clock to read and to sleep on,
// so the tests can run days of schedule in milliseconds.
//
// The rule is one function, Due, and the loop just asks it. What it looks at is each destination's
// status.json, which is written after every run. So a restart, a manual `run`, or a run by another
// process is all seen the same way: the loop does not have to remember anything.
package schedule

import (
	"context"
	"fmt"
	"regexp"
	"strconv"
	"strings"
	"time"

	"github.com/deanblackborough/running-training-and-logs/backup/internal/status"
)

// Default is 06:30, half an hour after the app's own daily sync, so a backup holds the new runs.
var Default = At{Hour: 6, Minute: 30}

const (
	// RetryAfterFailure is how long to wait before trying again after a run that failed. A run
	// with only warnings is not a failure and is not repeated.
	RetryAfterFailure = time.Hour

	// VerifyEvery is how often the newest backup is restored into a temporary folder and checked.
	// A verify that failed is tried again at the next run, not left for a week.
	VerifyEvery = 7 * 24 * time.Hour

	// longestSleep is the longest the loop sleeps without looking at the clock again. A computer
	// that was asleep, or a clock that was corrected, then costs a minute and not a day.
	longestSleep = time.Minute
)

// At is a time of day, on the clock of whatever time zone the program runs in (TZ).
type At struct{ Hour, Minute int }

func (a At) String() string { return fmt.Sprintf("%02d:%02d", a.Hour, a.Minute) }

var clock = regexp.MustCompile(`^(\d{1,2}):(\d{2})$`)

// Parse reads a setting such as "06:30". "off" (or no, none, never) means never, and blank means
// def, as in the app. The error says what was wrong and leaves it to the caller to name the setting.
func Parse(text string, def At) (at At, on bool, err error) {
	text = strings.ToLower(strings.TrimSpace(text))
	switch text {
	case "":
		return def, true, nil
	case "off", "no", "none", "never":
		return At{}, false, nil
	}
	if m := clock.FindStringSubmatch(text); m != nil {
		hour, _ := strconv.Atoi(m[1])
		minute, _ := strconv.Atoi(m[2])
		if hour <= 23 && minute <= 59 {
			return At{Hour: hour, Minute: minute}, true, nil
		}
	}
	return At{}, false, fmt.Errorf("must look like 06:30, or be 'off', not %q", text)
}

func (a At) onDay(t time.Time, days int) time.Time {
	year, month, day := t.Date()
	return time.Date(year, month, day+days, a.Hour, a.Minute, 0, 0, t.Location())
}

// Previous is the latest time of day a that is not after t, in t's time zone.
func (a At) Previous(t time.Time) time.Time {
	slot := a.onDay(t, 0)
	if slot.After(t) {
		slot = a.onDay(t, -1)
	}
	return slot
}

// Next is the first time of day a that is after t.
func (a At) Next(t time.Time) time.Time {
	slot := a.onDay(t, 0)
	if !slot.After(t) {
		slot = a.onDay(t, 1)
	}
	return slot
}

// Due is when one destination next needs a run, given what its status.json says (st is nil when
// there is none, or it could not be read). A time that is not after now means "now".
//
//   - Never run, or the last run finished before the most recent slot (the computer was off, or
//     the program was not running): now. That is the catch-up, and it is also what makes a new
//     install back up at once, so the health check has something to look at.
//   - The last run failed: RetryAfterFailure after it, but not later than the next slot.
//   - Otherwise the next slot.
func Due(now time.Time, at At, st *status.Status) time.Time {
	next := at.Next(now)
	if st == nil || st.Finished.Before(at.Previous(now)) {
		return now
	}
	if !st.OK {
		if retry := st.Finished.Add(RetryAfterFailure); retry.Before(next) {
			return retry
		}
	}
	return next
}

// Config is what Loop needs. Every field is required.
type Config struct {
	At    At
	On    bool // false is "off": the loop does nothing but wait
	Dests []string
	Now   func() time.Time
	Sleep func(ctx context.Context, d time.Duration) error

	// Run makes a backup into every destination. Verify restores a destination's newest backup
	// into a temporary folder, checks it, and records the outcome in its status.json.
	Run    func()
	Verify func(dest string)
	Logf   func(format string, args ...any)
}

// Loop backs up on schedule until ctx is cancelled. A run that is in progress when that happens
// finishes first.
func Loop(ctx context.Context, c Config) {
	if !c.On {
		c.Logf("Backing up by itself is off, so this waits and does nothing. `run` still backs up.")
		<-ctx.Done()
		return
	}
	var lastRun, announced time.Time
	for ctx.Err() == nil {
		now := c.Now()
		due := c.due(now, lastRun)
		if due.After(now) {
			if !due.Equal(announced) {
				c.Logf("Next backup: %s.", due.Format("Mon 2006-01-02 15:04 MST"))
				announced = due
			}
			if c.Sleep(ctx, min(due.Sub(now), longestSleep)) != nil {
				return
			}
			continue
		}
		lastRun = now
		c.Run()
		c.verifyDue()
	}
}

// due is the earliest time any destination needs a run. A run that left no record in a
// destination (its status.json could not be written, say) is not repeated for RetryAfterFailure,
// whatever the files say, so that a destination that cannot be written does not make this run
// again and again.
//
// A record is looked for at whole-second precision. status.json keeps whole seconds (status.Write
// truncates them) and the clock does not, so the time a run recorded is up to a second earlier
// than lastRun, which is the clock's reading when the loop started it. Compared as they are, most
// runs that did record themselves would look as if they had not, and a healthy destination would
// wait out the hour: pushing back a slot that is less than an hour away.
func (c Config) due(now, lastRun time.Time) time.Time {
	var earliest time.Time
	lastRunSecond := lastRun.Truncate(time.Second)
	for _, dest := range c.Dests {
		var st *status.Status
		if read, err := status.Read(dest); err == nil {
			st = &read
		}
		d := Due(now, c.At, st)
		if !lastRun.IsZero() && (st == nil || st.Finished.Before(lastRunSecond)) {
			d = laterOf(d, lastRun.Add(RetryAfterFailure))
		}
		if earliest.IsZero() || d.Before(earliest) {
			earliest = d
		}
	}
	return earliest
}

func laterOf(a, b time.Time) time.Time {
	if b.After(a) {
		return b
	}
	return a
}

// verifyDue checks the destinations that have a backup from the last run and have not been
// verified for a week, or whose last verify failed.
func (c Config) verifyDue() {
	for _, dest := range c.Dests {
		st, err := status.Read(dest)
		if err != nil || !st.OK || st.Backup == "" {
			continue
		}
		if v := st.Verify; v == nil || !v.OK || c.Now().Sub(v.Finished) >= VerifyEvery {
			c.Verify(dest)
		}
	}
}

// Sleep waits for d, or until ctx is cancelled, which it reports as an error.
func Sleep(ctx context.Context, d time.Duration) error {
	timer := time.NewTimer(d)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-timer.C:
		return nil
	}
}
