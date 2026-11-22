-- Two things Garmin already sends for every run, now kept as columns (plan M5b, decision D20).
--
-- Time in each heart rate zone comes from Garmin's activity list entry (hrTimeInZone_1 to _5).
-- The zones are the ones Garmin used on the day, so changing your zones later doesn't rewrite old
-- runs. The five add up to no more than the run's time: the rest is time below zone 1, or with no
-- heart rate reading.
--
-- The run, walk and stand split comes from the activity detail (splitSummaries: RWD_RUN, RWD_WALK
-- and RWD_STAND). Together they add up to the run's time.
--
-- Every column stays NULL when Garmin gave nothing. NULL means "not recorded", never zero.
ALTER TABLE activities ADD COLUMN zone1_s REAL;
ALTER TABLE activities ADD COLUMN zone2_s REAL;
ALTER TABLE activities ADD COLUMN zone3_s REAL;
ALTER TABLE activities ADD COLUMN zone4_s REAL;
ALTER TABLE activities ADD COLUMN zone5_s REAL;
ALTER TABLE activities ADD COLUMN run_s REAL;
ALTER TABLE activities ADD COLUMN walk_s REAL;
ALTER TABLE activities ADD COLUMN stand_s REAL;
ALTER TABLE activities ADD COLUMN run_distance_m REAL;
ALTER TABLE activities ADD COLUMN walk_distance_m REAL;
