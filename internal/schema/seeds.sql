-- E-2019: the enum mirror seeds, reconciled on every connect.
--
-- These tables are the ED-1506 SQL mirrors of Go enums. They are DATA
-- derived from code, not schema, which is why they live here and not in the
-- baseline migration: a migration runs once, and a mirror that runs once stops
-- being a mirror the moment the Go enum it mirrors is edited.
--
-- schema.Seed() execs this file after every goose run, which is the same
-- cadence schema.sql had before E-2019 -- so E-1659's self-heal survives the
-- move to goose: a row seeded under an old slug or label is reconciled by the
-- upsert on the next connect, before monitor.DB()'s VerifyIntegrity gates read
-- it. INSERT OR IGNORE could not do that; it would skip the existing id, leave
-- the stale slug, and fail the gate closed.
--
-- Statements were lifted verbatim from internal/schema/schema.sql. gate_kinds
-- kept schema.sql's INSERT OR IGNORE until E-2020 made it an upsert like the
-- others: IGNORE never reconciles, so a drifted gate_kinds row fail-closed every
-- connect and nothing -- not a connect, not `endless db upgrade` -- could repair
-- it.
--
-- Every statement must stay idempotent and safe to re-run against a populated
-- production database. Nothing but enum mirrors belongs in this file.

INSERT INTO process_kinds (id, slug, label) VALUES
    (1, 'tmux', 'Tmux pane'),
    (2, 'pid',  'OS process')
ON CONFLICT(id) DO UPDATE SET slug = excluded.slug, label = excluded.label;

INSERT INTO deliveries (id, slug, label, merges_locally, submits_externally, receiver_uses_endless, settles_as) VALUES
    (1, 'land', 'Land', 1, 0, 0, 'assumed'),
    (2, 'pr', 'Pull request', 0, 1, 1, 'merged'),
    (3, 'upstream', 'Upstream', 0, 1, 0, 'merged'),
    (4, 'outcome', 'Outcome', 0, 0, 0, 'completed')
ON CONFLICT(id) DO UPDATE SET slug = excluded.slug,
    label = excluded.label,
    merges_locally = excluded.merges_locally,
    submits_externally = excluded.submits_externally,
    receiver_uses_endless = excluded.receiver_uses_endless,
    settles_as = excluded.settles_as;

INSERT INTO task_types (id, slug, label, deliverable, isolation, interaction, done_signal, acceptance, lane, auto_spawnable, lands, requires_verify_suite, settles_on_land, plan_target, converts_on_approval, must_itemize, ships_in_release, collects_shipments, requires_justification, framing_field, title_verb_category, title_needs_lead_verb, deliveries, default_delivery) VALUES
    (1, 'todo', 'Todo', 'landed', 'project-worktree', 'plan-driven', 'unverified', 'confirmed-or-assumed', 'verification', 1, 1, 1, 1, 1, 0, 1, 1, 0, 0, 'context', 'action', 1, 'land,pr,upstream', 'land'),
    (2, 'bugfix', 'Bugfix', 'landed', 'project-worktree', 'plan-driven', 'unverified', 'confirmed-or-assumed', 'verification', 1, 1, 1, 1, 1, 0, 1, 1, 0, 0, 'context', 'action', 1, 'land,pr,upstream', 'land'),
    (3, 'research', 'Research', 'outcome', 'project-worktree', 'collaborative', 'unreviewed', 'completed', 'review', 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 'brief', 'investigation', 1, 'outcome', 'outcome'),
    (4, 'epic', 'Epic', 'descendants', 'project-worktree', 'collaborative', 'none', 'completed', 'completion', 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 'context', 'none', 1, 'land', 'land'),
    (5, 'brainstorm', 'Brainstorm', 'outcome', 'project-worktree', 'collaborative', 'unreviewed', 'completed', 'review', 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 'brief', 'investigation', 1, 'outcome', 'outcome'),
    (6, 'plan', 'Plan', 'none', 'project-worktree', 'collaborative', 'none', 'none', 'none', 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 'brief', 'action', 1, 'land,pr,upstream', 'land'),
    (7, 'release', 'Release', 'landed', 'project-worktree', 'plan-driven', 'unverified', 'confirmed-or-assumed', 'verification', 0, 1, 0, 1, 0, 0, 0, 0, 1, 0, 'context', 'none', 0, 'land', 'land')
ON CONFLICT(id) DO UPDATE SET slug = excluded.slug,
    label = excluded.label,
    deliverable = excluded.deliverable,
    isolation = excluded.isolation,
    interaction = excluded.interaction,
    done_signal = excluded.done_signal,
    acceptance = excluded.acceptance,
    lane = excluded.lane,
    auto_spawnable = excluded.auto_spawnable,
    lands = excluded.lands,
    requires_verify_suite = excluded.requires_verify_suite,
    settles_on_land = excluded.settles_on_land,
    plan_target = excluded.plan_target,
    converts_on_approval = excluded.converts_on_approval,
    must_itemize = excluded.must_itemize,
    ships_in_release = excluded.ships_in_release,
    collects_shipments = excluded.collects_shipments,
    requires_justification = excluded.requires_justification,
    framing_field = excluded.framing_field,
    title_verb_category = excluded.title_verb_category,
    title_needs_lead_verb = excluded.title_needs_lead_verb,
    deliveries = excluded.deliveries,
    default_delivery = excluded.default_delivery;

INSERT INTO gate_kinds (id, slug, label) VALUES
    (1, 'revisit', 'Revisit'),
    (2, 'relay', 'Relay')
ON CONFLICT(id) DO UPDATE SET slug = excluded.slug, label = excluded.label;

INSERT INTO session_task_relations (id, slug, label) VALUES
    (1, 'claimed',    'Claimed'),
    (2, 'filed',      'Filed'),
    (3, 'revisited',  'Revisited'),
    -- E-1696. Ids are APPENDED, never renumbered: they are persisted in
    -- session_tasks.relation_id, so inserting in the middle would reclassify
    -- live rows. Prominence order is Relation.Rank() in Go, not the id.
    (4, 'referenced', 'Referenced'),
    (5, 'touched',    'Touched'),
    -- E-2291: renamed 2 surfaced→filed and 5 queued→touched (a label change,
    -- upserted onto existing rows here), and appended 6.
    (6, 'bound',      'Bound'),
    -- E-2405: a task this session spawned. Appended like E-1696's ids.
    (7, 'spawned',    'Spawned')
ON CONFLICT(id) DO UPDATE SET slug = excluded.slug, label = excluded.label;

-- E-1813: the rating-level mirrors of rating.Level, one table per axis. Ids 2
-- and 4 are deliberately unseeded; see internal/rating.
INSERT INTO complexity_levels (id, slug, label) VALUES
    (1, 'low',    'Low'),
    (3, 'medium', 'Medium'),
    (5, 'high',   'High')
ON CONFLICT(id) DO UPDATE SET slug = excluded.slug, label = excluded.label;

INSERT INTO risk_levels (id, slug, label) VALUES
    (1, 'low',    'Low'),
    (3, 'medium', 'Medium'),
    (5, 'high',   'High')
ON CONFLICT(id) DO UPDATE SET slug = excluded.slug, label = excluded.label;
