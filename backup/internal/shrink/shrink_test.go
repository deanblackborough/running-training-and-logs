package shrink

import (
	"reflect"
	"testing"
)

func TestAWipedTableIsFound(t *testing.T) {
	got := Compare(map[string]int64{"activities": 879, "laps": 11204}, map[string]int64{"activities": 12, "laps": 11204})
	want := []Finding{{Table: "activities", Before: 879, After: 12}}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("got %v", got)
	}
	if got[0].String() != "activities 879 → 12" {
		t.Fatalf("String = %q", got[0].String())
	}
}

func TestOrdinaryChangesAreNotFound(t *testing.T) {
	cases := map[string]struct{ before, after int64 }{
		"growing":                      {100, 130},
		"unchanged":                    {100, 100},
		"a few rows fewer":             {100, 96},
		"the very last rows of a tiny": {3, 0},    // under the 5-row floor
		"exactly twenty percent":       {100, 80}, // not more than twenty
		"empty both times":             {0, 0},
	}
	for name, c := range cases {
		if got := Compare(map[string]int64{"t": c.before}, map[string]int64{"t": c.after}); len(got) != 0 {
			t.Errorf("%s: found %v", name, got)
		}
	}
}

func TestTheEdgeJustPastTheLimitsIsFound(t *testing.T) {
	if got := Compare(map[string]int64{"t": 100}, map[string]int64{"t": 79}); len(got) != 1 {
		t.Errorf("21%% lost was not found")
	}
	if got := Compare(map[string]int64{"t": 5}, map[string]int64{"t": 0}); len(got) != 1 {
		t.Errorf("5 of 5 rows lost was not found")
	}
	if got := Compare(map[string]int64{"t": 10}, map[string]int64{"t": 5}); len(got) != 1 {
		t.Errorf("5 of 10 rows lost was not found")
	}
	if got := Compare(map[string]int64{"t": 30}, map[string]int64{"t": 24}); len(got) != 0 {
		t.Errorf("exactly 20%% of 30 rows lost was found: that is not more than twenty percent")
	}
}

func TestATableThatHasGoneCountsAsHavingNoRows(t *testing.T) {
	got := Compare(map[string]int64{"plan_sessions": 40}, map[string]int64{})
	if len(got) != 1 || got[0].After != 0 {
		t.Fatalf("got %v", got)
	}
}

func TestANewTableIsIgnoredAndFindingsAreSortedByName(t *testing.T) {
	got := Compare(
		map[string]int64{"b": 100, "a": 100},
		map[string]int64{"b": 10, "a": 10, "brand_new": 500},
	)
	if len(got) != 2 || got[0].Table != "a" || got[1].Table != "b" {
		t.Fatalf("got %v", got)
	}
}
