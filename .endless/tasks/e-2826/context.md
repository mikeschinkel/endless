Found in the E-2254 planning session (2026-12-11). The parts that appear to exist only for priming:

- `endless task prime` (src/endless/task_cmd.py, src/endless/cli.py) and the prime handoff template, internal/templatecmd/templates/handoff/prime.md.tmpl.
- The prime job and its `prime.enabled` / `cap` opt-in: internal/autospawnjob/prime.go, internal/autospawnjob/settings.go, internal/config.
- The `primed` session state and `endless session primed`: internal/sessionstate, internal/sessionprimecmd, internal/hookcmd/primed.go, and the ◇ "primed" action glyph in internal/taskrow/taskrow.go.
- The drafted-plan challenge, which runs only when a primed session drafts a plan: src/endless/plan_challenge.py and _challenge_drafted_plan / _drafting_session_holds in src/endless/task_cmd.py.
- The cited-path check run when a primed session is resumed: internal/plancite, called from internal/hookcmd/primed.go.
- Migration internal/schema/migrations/00014_prime.go added prime storage.
- Docs: "Primed sessions" in docs/guide/orchestration.md (around line 806) and "Prime" in docs/guide/reference.md (around line 229).

On 2026-12-11 `endless jobs list` showed the prime job enabled in at least one project and at its cap (1 of 1).
