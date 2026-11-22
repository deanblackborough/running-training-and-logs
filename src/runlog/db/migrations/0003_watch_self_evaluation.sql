-- The watch's own post-run self evaluation, saved as Garmin records it (found in Phase 0 to come
-- through the API, in the activity detail JSON and in the FIT session message).
--
-- These are Garmin's raw numbers, not our enrichment. The app uses them to suggest a value for
-- the `feel` and `rpe` enrichment types, and the person confirms by saving. They stay NULL for runs
-- recorded before self evaluation was turned on, and for runs where the questions weren't answered.
ALTER TABLE activities ADD COLUMN watch_feel INTEGER;  -- 0, 25, 50, 75 or 100: very weak to very strong
ALTER TABLE activities ADD COLUMN watch_rpe INTEGER;   -- 10 to 100: perceived exertion 1 to 10, times ten
