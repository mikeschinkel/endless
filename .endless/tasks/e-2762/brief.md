## Objective
Let a verification suite name the remote hosts it must pass on (for example a Windows VM), so that a task cannot reach unlanded, and so cannot be landed, until its suite has passed at the same commit locally and on every host it names.

## Success criteria
- A suite that names hosts does not reach unlanded until a user verify has passed at the current commit on each named host as well as locally.