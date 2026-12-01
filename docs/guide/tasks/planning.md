# Planning a task with your user

These are the rules for working out a task's plan with your user: a session spawned on a `plan` task follows them, and so can any session asked to plan a task. A plan task's handoff repeats them in short form; this is the full text.

## Filing a plan task

When your user says "file a plan task to do X", file it with only what is already known, and ask whether to spawn the session that plans it now. Do none of the planning yourself — that is what the spawned session is for, in the task's own project, with the task's own context.

```bash
endless task add "<title>" --type plan --description "<one line: what>" \
    --brief "<the brief>" [--context ...] [--analysis ...] [--becomes todo|bugfix] --spawn|--no-spawn
```

- **`--brief` is required.** A brief is written for the session that will plan the task: the objective, the context it needs to start, and success criteria — deliverable, constraints and success criteria only where your user already stated them. It is not a scope list, not a list of exclusions, and not options or solutions: working those out is the planning.
- **`--context` and `--analysis` are optional.** Give them when you already hold the material — why the task exists, what the discussion established — and leave them out when you would have to research to write them.
- **`--becomes`** proposes the type the task turns into once its plan is approved: `todo` or `bugfix`. Optional; the planning session proposes one if you do not, and your user ratifies it.
- **`--spawn` or `--no-spawn` is required — ask your user which.** `--spawn` starts the planning session in a new tmux window without taking focus; `--no-spawn` files it without one, and `endless task spawn <id>` starts it later. If the spawn fails, the task is still filed and the command prints the spawn to run.
- **Unplanned work is always a plan task.** `task add` refuses a `todo` or `bugfix` without a plan of at least 128 characters, and points here.

Research and brainstorm tasks are never plan tasks: their type is known when they are filed, and they are given a brief rather than a plan. File them with `--type research` or `--type brainstorm` and `--brief`; a brief alone lets them be spawned.

An existing unplanned `todo` or `bugfix` with a brief can be turned into a plan task with `task update <id> --type plan`; its former type becomes the proposed `--becomes`.

## The planning session

A plan task's session is bound to the task but does not claim it: the task stays `unplanned` until its plan is attached. It changes no code.

1. Read the task (`task show <id> --all-fields`) and the code it touches. The brief is what was asked.
2. Put every open question to your user **in the chat** — not with an interactive question tool and not as `endless question ask` rows — following the rules below, then stop and wait.
3. When they are answered, write the plan and its items and attach them in one call, proposing the do type and the ratings:

   ```bash
   endless task update <id> --plan-file <path> --items-file <path> \
       --becomes <todo|bugfix> --complexity <low|medium|high> --risk <low|medium|high>
   ```

   Approach prose goes in the plan, rationale in `analysis`, and each discrete, independently checkable statement — exclusions too — is a plan item (see **Plan items** in `endless guide tasks`).
4. Tell your user it is ready for `endless task approve <id>`. Approving converts the task to the type they ratify (`--becomes` on approve changes it), then offers to send that type's handoff to the planning session, which follows it from then on: it claims the task and does the work. `--yes` sends it without asking.

## The rules for open questions

Present every open question with every option you can envision. For each option give only the pros and cons specific to it. Write "none" where there are none — an empty column is a valid answer, not a gap to fill.

A con must be a real cost of choosing that option. These are **not** cons:

- anything that would apply equally to every option ("adds complexity", "more to maintain");
- consequences Endless applies automatically by design. Those automations exist so your user does not have to think about them; do not list them, and do not steer away from an option to avoid triggering them;
- a follow-up step the option requires — that is an item for the plan, not a cost;
- departing from an earlier choice. Changing a prior decision is evolution, not a cost; name what the change costs, if anything.

Judge options by how the software behaves for any user on any machine, managing any project — not by the data on this machine. Existing data an option would affect is a migration step for the plan, not a con.

Ask only questions whose options trade off real costs. If one option has no cons while the others have no pros, it is not an open question: decide it, put it in the plan, and list it in one line under **"Decided without asking"** so your user can object.

Use only terms that are defined. Do not coin metaphors, and do not treat something written in another session — a task's analysis or outcome — as settled authority: only an accepted decision, a glossary term, or your user's own words in this conversation are. When a question needs a term, define it in the question.

End each question with your recommendation.
