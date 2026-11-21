-- The starting enrichment types (docs/PLAN.md, section 4). These are proposals: change them from
-- the "manage types" page later (milestone M4), or add a new numbered migration. Don't edit
-- this file once it has been applied.
INSERT INTO enrichment_types
    (key, label, value_kind, scale_min, scale_max, scale_hint, show_by_default, sort_order)
VALUES
    ('title',    'Title',        'text',  NULL, NULL, 'Shown in place of the Garmin name',   1, 10),
    ('notes',    'Notes',        'text',  NULL, NULL, NULL,                                  1, 20),
    ('feel',     'How it felt',  'scale', 1,    5,    '1 = bad, 5 = great',                  1, 30),
    ('rpe',      'Effort (RPE)', 'scale', 1,    10,   '1 = very easy, 10 = maximal effort',  1, 40),
    ('back',     'Back',         'scale', 0,    10,   '0 = no pain, 10 = unable to run',     1, 50),
    ('achilles', 'Achilles',     'scale', 0,    10,   '0 = no pain, 10 = unable to run',     1, 60);
