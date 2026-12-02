# E-2698 synthesis: how Endless's release and publishing commands obtain credentials

## The problem

`endless project release` (E-2689) has to dispatch a GitHub Actions workflow and follow its run, so it needs a write-capable credential on the local machine. Mike's current setup (gh with GH_TOKEN and GITHUB_TOKEN unset, so gh falls back to its keychain login) is his alone. The brainstorm widened the question from "how does release get a GitHub token" to "how does Endless handle local secrets in general", because AWS, Azure, GCP and others will follow, and a GitHub-only mechanism would be thrown away.

Scope is credentials on the developer's machine. Secrets inside CI runners (Actions secrets, OIDC trusted publishing to registries) are a separate concern.

## Threat and goal

- **Threat:** an agent session is prompt-injected by a bad actor and turned against the user's secrets.
- **Goal:** the strong version where possible. An agent must not be able to obtain or use a secret even under injection. Endless should impose what it can and recommend best practice for the rest.

## Insights that shaped the design

1. **Hiding the source code does not protect the secret.** Even without the source, an agent can run the Endless binary, and anything Endless can fetch without a human, the agent can fetch by invoking Endless. The boundary that works in both self_dev and PRODUCT is **human presence at the moment the secret is released** (a touch, Touch ID, a confirm prompt, a browser approval), enforced **at the storage, not at the caller**. A prompt that Endless adds in front of an ungated helper is useless, because the agent can run the helper itself.
2. **Bounded operations still matter (Mike's point).** Endless runs only the requests built into it, so an agent that invokes Endless can only trigger those operations. That holds only if:
   - the token never leaves the Endless process (no print command, no child-process env), which is why Endless calls the API itself;
   - operation targets (which workflow, which repo) come from main or user scope, never a worktree the agent can write;
   - the agent cannot read the master directly (insight 1).
3. **Prefer signing over storing.** Every serious provider separates a master credential from short-lived narrow credentials minted from it: GitHub App → installation token (one repo, chosen permissions, 1 hour), AWS SSO → STS, GCP impersonation, Azure, Kubernetes TokenRequest (E-2720). E-2721 found that a decryption key derived from a signature is a **permanent secret** once one approval is won. A minted token expires in an hour and can be revoked at once. So mint wherever the provider allows, and use the encrypted store only for static secrets.
4. **ssh-agent is the flagship backend, and endless-go stays cgo-free.** E-2721 proved with a pure-Go client:
   - it signs a GitHub App JWT as RS256 (online: minted and revoked a real installation token);
   - it derives a KEK from deterministic RSA and ed25519 signatures;
   - each use can be gated by `ssh-add -c`, by a YubiKey PIV touch through PKCS#11, or by 1Password or Bitwarden approval.

   Endless cannot ask the agent whether a key is gated; only YubiKey PIV attestation proves it. go-piv (cgo), purego, a separate `endless-secrets` helper and Go's coming cgo-without-a-toolchain (#81450) are all off the critical path. A helper would only be needed for attestation, and shelling out to `ykman` covers that.

## The design

**A profile has three parts:**
- **Source:** where the master lives, named by URI and never by value: `ssh-agent://<fingerprint>`, `cmd://…`, `env://…`, `op://…`, `vault://…`, later `keychain://…`. This is the Dagger model from E-2720. It also fits providers whose master is their own login session, such as AWS SSO, so the design does not assume every master is a signing key.
- **Minter:** turns the master into a short-lived, narrow credential. It has **mint and revoke**, because logout revokes almost nowhere (E-2720).
- **Operations:** the bounded built-in actions that may use the credential, with **a credential per capability**. Trigger and watch are separate, since narrow trigger credentials often cannot watch.

**Rules borrowed from, or set against, the field (E-2720):**
- Resolution reports which source it used, never the value.
- No environment variable silently overrides the configured source. This is the GH_TOKEN trap, and Claude Code's env scrub leaves GH_TOKEN in place.
- No silent plaintext fallback.
- A credential of unknown scope is treated as a full master.
- Approval and credential config live outside the repo.

**Presence tiers.** `endless doctor` nags the user up this ladder:

| Tier | Setup | Presence |
|---|---|---|
| 0 | nothing configured; Endless still works, and publishing says how to set up | none |
| 1 (default) | public Endless GitHub App + device flow, approved in the browser per release | browser approval |
| 2 | Keychain item behind Touch ID (Mac) | Touch ID per read |
| 3 | own GitHub App, key in a YubiKey PIV slot via ssh-agent (or 1Password/Bitwarden per-request) | touch per mint |
| flagged | helper command (op, Vault, lpass), `ssh-add -c` key, PAT in the encrypted store | unverified; opt-in and flagged on every use |

**Tier 1 details:**
- The Endless project registers one public GitHub App; users only install it on chosen repos. No private key or PAT sits on their machine, and the project runs no server.
- Each release runs device flow in the system browser, not a webview: a webview has no GitHub session and RFC 8252 advises against it.
- The user token stays only in the Endless process's memory and is revoked when the command ends, so there is no 8-hour window.
- Caveat: an agent with browser automation could click Authorize on `github.com/login/device`. doctor advises blocking that page in the Claude Chrome extension and Computer Use.

**Agent gating.** Publishing is human-only at first: `project release` joins E-2162's refused-for-agents list. Agent runs under prior approval come later. The sketch: the user approves a specific release with presence; Endless mints a one-repo, short-lived token tied to that approval; the agent's run uses it; the master never leaves the gate.

**Onboarding.** A new user installs Endless and sets up nothing. Publishing commands explain how to start, and doctor nags. `endless secrets setup <provider>` leads the setup, and Claude may explain but the human acts, since the point is that the human holds the key.

## Decisions filed

- **ED-1692:** publishing commands call the GitHub REST API directly, not gh (accepted).
- **ED-1693:** publishing credentials are configured in user scope, never in a repo (accepted).
- **ED-1694:** credential backends are tiered by whether Endless can verify human presence (accepted, on condition that onboarding stays low-friction).
- **ED-1695:** publishing commands are human-only first; agent runs with prior approval come later, once Endless' developer is comfortable with the workflow (proposed; reworded as Mike asked).

## Follow-ups

Epic **E-2722**, "Build the local secrets broker", has these children (all plan tasks, not spawned):
- **E-2723 (now):** broker core + GitHub provider + the guide section on sign-over-store. Blocks E-2689.
- **E-2726 (next):** device-flow onboarding with the public Endless GitHub App and `endless secrets setup github`. Blocked by E-2723.
- **E-2727 (later):** static-secret store under a signature-derived key, with multiple recipients so spare YubiKeys act as backups. Blocked by E-2723.
- **E-2724 (later):** Keychain backend behind Touch ID. Needs signed binaries (E-716).
- **E-2728 (later):** YubiKey touch-policy attestation at enrollment.
- **E-2725 (later):** agent publishing with prior approval.

Outside the epic:
- **E-2729 (later):** search Forgejo's Codeberg tracker and draft a feature request for scoped, expiring tokens, for Mike to submit.
- **E-2720, E-2721 (completed):** the research this synthesis draws on.

Folded into existing tasks:
- **E-2162:** add `project release` to the user-only commands.
- **E-2285:** add the credentials security-tier check and the browser and Computer Use advice to `endless doctor`.

E-2689's P22 exclusion stands until E-2723 lands.

## Parked, not filed

- **Vault/OpenBao, Infisical, Phase, Bitwarden SM, Doppler, Conjur:** don't build on them. They already fit as flagged helper sources. Revisit if a team user needs shared secrets, which is what they solve.
- **A hosted approval service** as a possible revenue stream. It would make Endless a trust anchor in a hard business. Recorded as an idea only.
- **Yubico OTP** (the typed string from a short touch) is not part of the design. It needs a validation server and a captured unused OTP can be used once, while the PIV and ssh-agent paths never emit a typeable string.
