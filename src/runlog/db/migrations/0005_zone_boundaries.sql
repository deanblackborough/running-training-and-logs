-- The heart rate zone boundaries in force on the day of each run (plan M5c, decision D22).
--
-- Garmin changes your zones as the maximum heart rate it uses changes (174, 175 and 177 across the
-- real runs), so the same time in "zone 3" meant slightly different heart rates on different days.
-- The boundaries are in the FIT file already downloaded: the session's time-in-zone record lists
-- six numbers, the lowest heart rate of zones 1 to 5 and then the top of zone 5.
--
-- Zone 1 starts at zone1_low_bpm, zone 2 at zone2_low_bpm and so on. A zone ends one beat before
-- the next one starts, and zone 5 ends at zone5_high_bpm. Below zone1_low_bpm is "below zone 1".
--
-- All six stay NULL when a run has no such record. NULL means "not recorded": the boundaries are
-- never filled in from today's zones.
ALTER TABLE activities ADD COLUMN zone1_low_bpm INTEGER;
ALTER TABLE activities ADD COLUMN zone2_low_bpm INTEGER;
ALTER TABLE activities ADD COLUMN zone3_low_bpm INTEGER;
ALTER TABLE activities ADD COLUMN zone4_low_bpm INTEGER;
ALTER TABLE activities ADD COLUMN zone5_low_bpm INTEGER;
ALTER TABLE activities ADD COLUMN zone5_high_bpm INTEGER;
