Objective: when a Claude session's bind to its task is declined at session start, retry the bind before giving up, and when it still fails, say why.

Mike's framing: a retry can only help. Failures a retry fixes stop happening; failures it cannot fix fail exactly as often as they do now. So retry, with a short bounded backoff.

When retries are exhausted, the message names the actual reason the bind was declined, including the session and tmux pane holding the worktree lock or the task when that is the reason, instead of the current guess ("most often because another live session already holds this worktree's lock"). Each decline and its reason is logged so a failure can be diagnosed afterwards.

Evidence (2026-12-03): the planning session spawned for go-doterr E-2736 was told its bind was declined. The worktree lock in go-doterr/.endless/worktrees/e-2736 named that session's own Claude session id, pid and pane; `endless worktree current` showed no other holder; no Endless session row existed for the process; and nothing logged the decline's reason. The guessed message led that session to blame its spawner (go-secrets E-2730's session), which never held the task or the worktree.
