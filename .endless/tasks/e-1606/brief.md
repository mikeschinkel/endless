Decide whether verify suites should start from declared fixture data loaded by an `endless verify seed` command, and if so what the fixtures look like.

Today a sandbox database starts empty and each suite builds the state it needs (epics with children, sessions, background-agent rows) by running real `endless` commands in setup or checks. The `seed = [...]` field exists in verify.toml, but the runner refuses it (ErrSeedNotSupported) and no suite uses it.

Start with research, then discuss with Mike:
1. Survey the suites that build their own state (about 121 legacy verify.sh and 7 verify.toml). Group the starting states they build and measure how much repeats across suites.
2. From that, sketch what fixture formats would actually be needed (tasks, sessions, background agents, links, statuses) and what each would cost to keep in step with schema changes.
3. Weigh fixtures plus a seed command against the status quo, or against a lighter option such as shared setup scripts.

Nothing is decided. The outcome should give Mike enough to choose: build it (with a format), take a lighter route, or drop it.
