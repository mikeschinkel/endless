The shared guard in `.endless/tasks/_guard.sh` stops a verify suite running
outside the isolation the runner builds. It looks for a reachable Endless
config directory and refuses when it finds one — except for the single config
directory the runner itself writes into the run's temporary HOME, which it
exempts by name and by content.

That exemption also requires the directory to hold nothing but the runner's
config file. Nothing about the guard's purpose depends on that, but a `gotest`
or `pytest` check run earlier in the same manifest writes a log directory
beside the file, and from then on the exemption no longer matches: the guard
reads a correctly isolated run as a direct one and refuses the suite. The
refusal names the config directory the runner itself created, which points the
reader at the isolation rather than at the ordering.

Found while converting a script suite to a manifest, and diagnosed to the same
cause independently by a second session the same day. The standing direction is
that every task not yet landed converts to a manifest, so each conversion that
puts a harness-sourcing shell check after its test checks meets this, and the
only way through is to know the ordering rule in advance.
