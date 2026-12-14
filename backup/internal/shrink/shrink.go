// Package shrink is the alert for data that suddenly gets smaller. A backup that merely matches
// the database it was copied from passes every check even when a bug has just deleted the data, so
// the new backup is also compared with the one before it.
package shrink

import (
	"fmt"
	"sort"
)

// A table has shrunk when it lost at least MinRowsLost rows and more than MaxLostFraction of them.
// Both are tuning knobs: pasting a plan over a week replaces its sessions, which will sometimes
// trip them, and that is the right direction to be wrong in.
const (
	MinRowsLost     = 5
	MaxLostFraction = 0.20
)

// Finding is one table that shrank.
type Finding struct {
	Table         string
	Before, After int64
}

func (f Finding) String() string {
	return fmt.Sprintf("%s %d → %d", f.Table, f.Before, f.After)
}

// Compare lists the tables that shrank between two backups, by name. A table that has gone
// altogether counts as having no rows; a table that is new is ignored.
func Compare(before, after map[string]int64) []Finding {
	var found []Finding
	for table, was := range before {
		now := after[table]
		lost := was - now
		if lost >= MinRowsLost && float64(lost) > MaxLostFraction*float64(was) {
			found = append(found, Finding{Table: table, Before: was, After: now})
		}
	}
	sort.Slice(found, func(i, j int) bool { return found[i].Table < found[j].Table })
	return found
}
