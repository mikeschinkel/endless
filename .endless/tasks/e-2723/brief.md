Objective: the minimum broker that lets endless project release get a GitHub credential without exposing it to an agent, built so other providers fit later. Read E-2698's outcome first.
Must have:
- Profiles in user scope only (ED-1693), each naming a source by URI (ssh-agent key fingerprint, cmd://, env://, op://, keychain:// later) and a credential per capability (write for trigger, read for watch).
- A minter interface with mint and revoke; the GitHub minter signs the App JWT through ssh-agent (golang.org/x/crypto/ssh/agent, always the RSA SHA-256 flag, per E-2721), exchanges it for an installation token narrowed to the repo and permissions the operation needs, and revokes it when the command ends.
- A GitHub REST client (ED-1692): versioned header, workflow dispatch, and following the run by polling runs and jobs rather than the Checks API.
- The token stays in the Endless process: no print command, no child-process env.
- Resolution reports which source it used, never the value. No environment variable silently overrides the configured source; no plaintext fallback. A credential of unknown scope is treated as a full master.
- Presence tier recorded per profile; unverified sources need an explicit opt-in and are flagged on every use (ED-1694).
- An endless guide section stating the rule to prefer signing (mint short-lived tokens) over storing, because a signature-derived decryption key is a permanent secret once one approval is won.
Keep endless-go cgo-free.
Unblocks E-2689 (which refuses its P22 credential work until this lands).