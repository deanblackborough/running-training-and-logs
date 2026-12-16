// Package retention decides which backups to keep. It never looks at a file, only at names and
// times, so it can be tested with made-up lists.
//
// The rule has three tiers, and a backup is kept if any tier keeps it:
//
//   - the newest backup of each of the most recent Daily days that have one,
//   - the newest backup of each of the most recent Weekly ISO weeks that have one,
//   - the newest backup of each of the most recent Monthly months that have one.
//
// Days, weeks and months are in UTC, like the names. "That have one" means a gap (the NAS was off
// for a week) does not shorten what is kept: it is the last N groups that exist, not the last N on
// the calendar. So a fault noticed after a month still has a backup from before it.
package retention

import (
	"errors"
	"fmt"
	"sort"
	"time"

	"github.com/deanblackborough/running-training-and-logs/backup/internal/store"
)

// Policy is how many of each tier to keep.
type Policy struct {
	Daily   int // at least 1
	Weekly  int // 0 turns the tier off
	Monthly int // 0 turns the tier off
}

// Default is 14 daily, 8 weekly and 12 monthly: at most 34 files.
var Default = Policy{Daily: 14, Weekly: 8, Monthly: 12}

// Validate refuses a policy that could delete every backup. It is the minimum that is safe, not
// the limits the settings are held to (those are a typing guard, and keeping more deletes nothing).
// The runner checks it before it makes or deletes anything, so a Policy that was never filled in
// (all zero, which keeps nothing) is refused too.
func (p Policy) Validate() error {
	if p.Daily < 1 {
		return errors.New("keep at least one daily backup")
	}
	if p.Weekly < 0 || p.Monthly < 0 {
		return errors.New("the number of weekly and monthly backups to keep cannot be negative")
	}
	return nil
}

// Select splits backups (in any order) into those to keep and those to remove, each newest first.
func Select(backups []store.Backup, p Policy) (keep, remove []store.Backup) {
	sorted := append([]store.Backup(nil), backups...)
	sort.Slice(sorted, func(i, j int) bool { return sorted[i].Time.After(sorted[j].Time) })

	kept := map[string]bool{}
	tier(sorted, p.Daily, func(t time.Time) string { return t.Format("2006-01-02") }, kept)
	tier(sorted, p.Weekly, func(t time.Time) string {
		year, week := t.ISOWeek()
		return fmt.Sprintf("%d-W%02d", year, week)
	}, kept)
	tier(sorted, p.Monthly, func(t time.Time) string { return t.Format("2006-01") }, kept)

	for _, b := range sorted {
		if kept[b.Name] {
			keep = append(keep, b)
		} else {
			remove = append(remove, b)
		}
	}
	return keep, remove
}

// tier marks the newest backup of each of the first n groups, going from newest to oldest.
func tier(newestFirst []store.Backup, n int, group func(time.Time) string, kept map[string]bool) {
	seen := map[string]bool{}
	for _, b := range newestFirst {
		key := group(b.Time.UTC())
		if seen[key] {
			continue // not the newest of its group
		}
		if len(seen) >= n {
			return // older groups than the n we keep
		}
		seen[key] = true
		kept[b.Name] = true
	}
}
