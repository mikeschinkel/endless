# E-2723 plan: Endless's side of the secrets broker

The broker itself (URI sources, presence, profile selection, the minter interface and the GitHub App minter) is built in go-secrets by E-2730, which blocks this task. The GitHub Actions helpers (dispatch, follow the run) are built in go-ghutil by E-2732 and called from gomion's release package (E-2347, ED-1688). This task is what Endless itself owns: where profiles are stored, the agent gate, the command a human uses to check a profile, and the guide section.

## Profile store

- Profiles live in user scope only (ED-1693), one file per profile under `~/.config/endless/secrets/`: `<name>.toml`, whose file name is the profile name. The directory is resolved through go-cfgstore's CLI config directory, the same place `config.json` lives, and each file is read through it; the contents are TOML, decoded with BurntSushi/toml (already a dependency).
- A new package `internal/secretstore` loads every `*.toml` in that directory into go-secrets' profile type. Other files in the directory are ignored, so E-2727's encrypted blobs can sit beside the profiles later. Field names follow go-secrets' profile type as E-2730 settles it; the file holds the source URI, the repo patterns, the App ID for an App key, the declared presence and the unverified opt-in, and never a secret value.
- An unknown key, a malformed file or a missing required field is refused, naming the file and key.
- The directory and each profile file are refused when owned by another user or writable by group or others, because a writer could redirect the source. The refusal says which file and the `chmod` that fixes it.
- Nothing about credentials is read from `.endless/config.json` (machine or project) or from a worktree.

## The broker in Endless

- `internal/secretstore` builds a go-secrets broker from the loaded profiles and injects Endless's gate: minting is refused when an agent is the actor (`agentenv.Present`), with a refusal shaped like `correct`'s (ED-1695). E-2725 later adds the approved path.
- One entry point for Endless callers (E-2689's `project release`, through gomion's package): given `owner/repo` and a capability, return an `http.Client` that authenticates with a freshly minted credential, plus a release function. The token never appears in its API.
- Commands that mint install SIGINT and SIGTERM handling that cancels the context, so revocation runs on every exit path; a failed revoke is printed, not ignored.
- Each use prints which profile and source it resolved (the URI, never the value), and for an unverified source the unverified flag with the declared presence mechanism, on stderr.

## `endless secrets check <owner/repo>`

- Go: `endless-go secrets check`. Python: a thin Click wrapper `endless secrets check` that passes through (the same shape as E-2689's P1), knowing that E-1063 will port it.
- Human-only: refuses when an agent is the actor.
- Reports: the profile file chosen, its source URI, presence and unverified flag, and every tie and overlap among profiles' repo patterns (ties as problems, overlaps naming the winner). Then, for each capability: mints the credential, makes one read call with it (list the repo's workflows, GET `repos/{owner}/{repo}/actions/workflows`), reports the permissions GitHub granted (or "unknown scope, treated as a full master" for a static token), and revokes. It never prints a token.
- Exits non-zero on any tie, refusal, failed call or failed revoke.

## Guide

A new top-level guide section, `secrets`, added to the guide index and the generated cross-reference (`/regenerate-guide`). It states the rule to prefer signing over storing — mint a short-lived narrow credential from a key the human gates, rather than store a secret — and why: a decryption key derived from a signature is a permanent secret once one approval is won, while a minted token expires within an hour and is revoked when the command ends. It also documents the profile directory and file format, the source schemes, presence and the unverified opt-in, that publishing is human-only, and `secrets check`.

## Build and tests

- `go.mod` requires a tagged go-secrets release (no `replace`; local work uses `go.work`). go-secrets has no `project release` yet, so that release is tagged by hand.
- A test builds `endless-go` with `CGO_ENABLED=0`.
- Tests use a temporary config directory, an in-process ssh-agent keyring (`agent.NewKeyring`) and an `httptest` GitHub; none touches the network or the user's agent. Tests reach a token only through `export_test.go`.
