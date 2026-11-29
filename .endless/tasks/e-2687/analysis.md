Answers given by Mike in session ES-1485 (E-2680 brainstorm, then /needs-plan E-2687):

- Q1: store `ships_in` as its own relation type and pull out a shared list of gating relation types, rather than storing it as a `blocks` row with a marker column, so "what ships in a release" is a plain query.
- Q2: the opt-in is a `releases` key in project `config.json`, not the presence of `release.toml`, so this task can ship and be tested without E-2689.
- Q3: epics never join a release; their children do.
- Q4: with several unfrozen open releases, `task add` refuses without `--release` or `--no-release`, rather than creating the task unassigned with a warning.
- Q5: the version in the title comes from the project's release kind (E-2689) reporting its last published release. A tag is not the same as a release (PyPI, npm and Homebrew publish separately), and asking GitHub directly would couple Endless to one provider. Until a kind can answer, the title is "Next release".
- Q6: this task writes the guide and contributing-task text; E-2689 writes the release task's handoff alongside the command, so each task's text is true when it lands.
- Q7: when a release is frozen, the new task joins a new or existing unfrozen release and the frozen release gets an exclusion plan item; withdrawing the item includes the task. Mike accepted this as a trial despite the cost of sometimes creating a release that is later removed, to see in use whether that is a problem.
- Q8: in a multi-module repo, each module has its own release task, because a child module that requires its parent's new version can only be released from a later commit than the parent's tag. Selecting the module is E-2689's (it owns the module list in `release.toml`); here, several open releases fall under Q4's refusal.
