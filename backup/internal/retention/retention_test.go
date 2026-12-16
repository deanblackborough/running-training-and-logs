package retention

import (
	"fmt"
	"math/rand"
	"testing"
	"time"

	"github.com/deanblackborough/running-training-and-logs/backup/internal/store"
)

func at(year int, month time.Month, day, hour int) store.Backup {
	moment := time.Date(year, month, day, hour, 30, 0, 0, time.UTC)
	return store.Backup{Name: store.Name(moment), Time: moment}
}

// days makes one backup a day at 06:30, ending on `last` and going back `n` days.
func days(last time.Time, n int) []store.Backup {
	var all []store.Backup
	for i := 0; i < n; i++ {
		moment := last.AddDate(0, 0, -i)
		all = append(all, store.Backup{Name: store.Name(moment), Time: moment})
	}
	return all
}

func names(list []store.Backup) map[string]bool {
	set := map[string]bool{}
	for _, b := range list {
		set[b.Name] = true
	}
	return set
}

var last = time.Date(2026, 12, 14, 6, 30, 0, 0, time.UTC)

func TestFewerBackupsThanTheRuleKeepsAreAllKept(t *testing.T) {
	keep, remove := Select(days(last, 5), Default)
	if len(keep) != 5 || len(remove) != 0 {
		t.Fatalf("kept %d, removed %d", len(keep), len(remove))
	}
}

func TestOnlyTheNewestDailyBackupsAreKeptWhenOtherTiersAreOff(t *testing.T) {
	all := days(last, 30)
	keep, remove := Select(all, Policy{Daily: 14})
	if len(keep) != 14 || len(remove) != 16 {
		t.Fatalf("kept %d, removed %d", len(keep), len(remove))
	}
	if !keep[0].Time.Equal(last) || !keep[13].Time.Equal(last.AddDate(0, 0, -13)) {
		t.Fatalf("kept the wrong ones: %v .. %v", keep[0].Time, keep[13].Time)
	}
}

func TestSeveralBackupsOnOneDayCountAsOneAndTheNewestWins(t *testing.T) {
	all := []store.Backup{at(2026, 12, 14, 6), at(2026, 12, 14, 21), at(2026, 12, 13, 6), at(2026, 12, 12, 6)}
	keep, remove := Select(all, Policy{Daily: 2})
	got := names(keep)
	if !got[at(2026, 12, 14, 21).Name] || !got[at(2026, 12, 13, 6).Name] || len(keep) != 2 {
		t.Fatalf("kept %v", got)
	}
	if len(remove) != 2 {
		t.Fatalf("removed %d", len(remove))
	}
}

func TestTheWeeklyTierKeepsTheNewestBackupOfEachOlderWeek(t *testing.T) {
	all := days(last, 70) // ten weeks of one a day
	keep, _ := Select(all, Policy{Daily: 14, Weekly: 8})
	kept := names(keep)
	// Every one of the last 8 ISO weeks has its newest backup kept.
	weeks := map[string]time.Time{}
	for _, b := range all {
		y, w := b.Time.ISOWeek()
		key := fmt.Sprintf("%d-%d", y, w)
		if cur, ok := weeks[key]; !ok || b.Time.After(cur) {
			weeks[key] = b.Time
		}
	}
	newestWeeks := map[string]bool{}
	for i := 0; i < 8*7; i += 7 {
		y, w := last.AddDate(0, 0, -i).ISOWeek()
		newestWeeks[fmt.Sprintf("%d-%d", y, w)] = true
	}
	for key := range newestWeeks {
		if !kept[store.Name(weeks[key])] {
			t.Errorf("the newest backup of week %s was not kept", key)
		}
	}
	if len(keep) > 14+8 || len(keep) < 14+5 {
		t.Fatalf("kept %d backups", len(keep))
	}
	// Something from nine weeks ago has gone.
	if kept[store.Name(last.AddDate(0, 0, -66))] {
		t.Error("a backup from over eight weeks ago was kept")
	}
}

func TestTheMonthlyTierReachesBackTwelveMonthsCountingThisOne(t *testing.T) {
	all := days(last, 420) // back to October 2025
	keep, remove := Select(all, Default)
	if len(keep) > 14+8+12 {
		t.Fatalf("kept %d, more than the rule allows", len(keep))
	}
	kept := names(keep)
	// December 2026 is the first of the twelve months, so January 2026 is the last: its newest
	// backup (the 31st) is kept, and December 2025's is not.
	if !kept[at(2026, 1, 31, 6).Name] {
		t.Error("the newest backup of January 2026 was not kept")
	}
	if kept[at(2025, 12, 31, 6).Name] {
		t.Error("a backup from December 2025 was kept: that is a thirteenth month")
	}
	if len(remove) == 0 {
		t.Error("nothing was removed from 420 backups")
	}
}

func TestAGapDoesNotShortenWhatIsKept(t *testing.T) {
	// The NAS was off for months: three backups, far apart. Every one is a different day, week and
	// month, so every one is kept, however old.
	all := []store.Backup{at(2026, 12, 14, 6), at(2026, 6, 1, 6), at(2025, 11, 3, 6)}
	keep, remove := Select(all, Default)
	if len(keep) != 3 || len(remove) != 0 {
		t.Fatalf("kept %d, removed %d", len(keep), len(remove))
	}
}

func TestTheNewestBackupIsAlwaysKept(t *testing.T) {
	keep, _ := Select(days(last, 100), Policy{Daily: 1})
	if len(keep) != 1 || !keep[0].Time.Equal(last) {
		t.Fatalf("kept %v", keep)
	}
}

func TestTheResultDoesNotDependOnTheOrderOfTheInput(t *testing.T) {
	all := days(last, 200)
	want, _ := Select(all, Default)
	shuffled := append([]store.Backup(nil), all...)
	rand.New(rand.NewSource(1)).Shuffle(len(shuffled), func(i, j int) { shuffled[i], shuffled[j] = shuffled[j], shuffled[i] })
	got, _ := Select(shuffled, Default)
	if len(got) != len(want) {
		t.Fatalf("%d != %d", len(got), len(want))
	}
	for i := range want {
		if got[i].Name != want[i].Name {
			t.Fatalf("differs at %d: %s != %s", i, got[i].Name, want[i].Name)
		}
	}
}

func TestAnEmptyListKeepsAndRemovesNothing(t *testing.T) {
	keep, remove := Select(nil, Default)
	if len(keep) != 0 || len(remove) != 0 {
		t.Fatalf("kept %d, removed %d", len(keep), len(remove))
	}
}

func TestAPolicyThatCouldDeleteEverythingIsRefused(t *testing.T) {
	for _, p := range []Policy{{Daily: 0}, {Daily: -1}, {Daily: 1, Weekly: -1}, {Daily: 1, Monthly: -1}} {
		if p.Validate() == nil {
			t.Errorf("%+v was accepted", p)
		}
	}
	for _, p := range []Policy{{Daily: 1}, Default, {Daily: 365, Weekly: 520, Monthly: 240}} {
		if err := p.Validate(); err != nil {
			t.Errorf("%+v was refused: %v", p, err)
		}
	}
}
