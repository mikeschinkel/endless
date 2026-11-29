# Managing Secrets with Claude Code CLI: A Practical Guide

The most important rule is to keep secrets out of the agent's reach instead of trying to hide them from an agent that can already reach them. Read-deny rules and CLAUDE.md instructions only cut down on accidental exposure. The real controls are: the OS-level sandbox with its `sandbox.credentials` deny/mask entries, short-lived and narrowly scoped credentials (AWS SSO/STS, fine-grained GitHub tokens, OIDC in CI), and injection at the point of use (wrappers, secret managers, or the sandbox proxy). Secret scanning and rotation catch whatever still gets through.

## TL;DR

- **Treat permission rules as guardrails, not a boundary.** Anthropic's own docs say a Bash deny rule "isn't a security boundary around the program," and Read denies don't stop "a Python or Node script that opens files itself." Real enforcement comes from turning on the sandbox with `allowUnsandboxedCommands: false`, adding `sandbox.credentials` deny entries for `~/.aws`, `~/.ssh`, and `~/.config/gh`, and setting `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1`. Note that the scrub deliberately leaves `GITHUB_TOKEN`/`GH_TOKEN` in place.
- **Let the agent use credentials without seeing them.** Short-lived AWS credentials go to a sandbox/dev account. Give the agent a read-only fine-grained GitHub PAT and keep the write token behind a wrapper you control. Use `op run`/Doppler/Infisical-style injection into specific commands rather than into Claude's own environment. Recent builds also offer sandbox masking, where the proxy swaps a placeholder for the real token only on requests to allowed hosts, which is the closest thing to "use but never see."
- **In GitHub Actions, prefer OIDC over stored keys.** Use OIDC (Anthropic workload identity federation, or Bedrock/Vertex) instead of a stored `ANTHROPIC_API_KEY`. Keep job permissions minimal, never check out untrusted PR heads under `pull_request_target`, avoid `allowed_non_write_users`, and pin the action by SHA. Every major 2025–2026 incident (Check Point's repo-config CVEs, "Comment and Control", Microsoft's `/proc/self/environ` finding) was prompt injection or repo config turning the agent's own credentials against it.

## Do These First (prioritized)

1. **Update Claude Code and `claude-code-action`.** Several credential-exfiltration bugs were fixed only in specific versions (details in the Incidents section). Auto-update covers the CLI. Pin the action to a commit SHA and bump it on purpose.
2. **Turn on the sandbox in user settings** (`~/.claude/settings.json`) with `enabled: true`, `allowUnsandboxedCommands: false`, `failIfUnavailable: true`, and `sandbox.credentials` deny entries for `~/.aws`, `~/.ssh`, `~/.config/gh`, `~/.docker/config.json`, `~/.netrc`, and similar. On Linux/WSL2 install `bubblewrap` and `socat`, and check with `/sandbox`.\[1\]
3. **Set `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1`** so Bash, hooks, and stdio MCP servers don't inherit your API keys.\[2\] Know that GitHub tokens survive the scrub.
4. **Add Read deny rules** for `.env*`, key files, and credential directories. These stop accidental reads by the file tools and recognized `cat`/`head`-style commands.
5. **Get long-lived secrets out of your shell environment and dotfiles.** Claude inherits whatever is in the shell that launched it. Use AWS IAM Identity Center/`aws-vault` for short-lived credentials, a read-only fine-grained PAT for `gh`, and `op run`-style injection for app secrets.
6. **Add a PreToolUse "secret-guard" hook** as a tripwire for `printenv`, `gh auth token`, `/proc/*/environ`, `aws configure export-credentials`, and similar commands.
7. **Install gitleaks as a pre-commit hook and enable GitHub push protection** on every repo the agent commits to.\[3\]
8. **Shorten local transcript retention** (`cleanupPeriodDays`), scan `~/.claude` for secrets now, and rotate anything you find.

## Key Findings

- **The defaults aren't secret-safe.** According to the official sandboxing page, with the sandbox on, sandboxed commands can by default read "Most of the machine, including credential files such as `~/.ssh` and `~/.aws/credentials`," and environment variables are "Inherited from Claude Code, including any secrets in its environment."\[1\] The sandbox is also off by default.\[1\] Out of the box, the only thing standing between the agent and your AWS keys is permission prompting.
- **Several things run outside the sandbox no matter what.** The sandbox wraps shell commands only.\[4\] The Read/Edit/WebFetch tools follow permission rules instead, and hooks, local MCP servers, the status line, and `apiKeyHelper` "run with your full access."\[1\] You have to cover both layers.
- **Anthropic now ships a "use without seeing" feature.** `sandbox.credentials` supports `"mode": "mask"`: commands see a per-session sentinel, and the sandbox proxy substitutes the real value only on outbound requests to the `injectHosts` you allow. It can even re-sign AWS SigV4 requests. It needs TLS termination by the proxy and is honored only from user, managed, or `--settings` scopes, never from a repo's `.claude/settings.json`.\[1\]
- **Transcripts are a secret store you didn't plan for.** Claude Code keeps session transcripts "locally in plaintext under `~/.claude/projects/` for 30 days by default."\[5\] Anything the agent read or printed, including a key, is sitting on disk in plaintext and in Anthropic's server-side retention window: 30 days for commercial accounts or consumer accounts with training off, 5 years for consumer accounts with training on.\[6\]
- **Agent-assisted commits leak more.** GitGuardian's State of Secrets Sprawl 2026 found a 1.5% global leak rate across 1.94 billion public commits in 2025, while "Commits co-authored by Claude Code leaked a key 3.2% of the time." That rate peaked at 31 secrets per 1,000 commits in August 2025 and fell to 13 per 1,000 by December, "effectively matching the human baseline." The same report counted 24,008 unique secrets in public MCP configuration files and "2,117 unique, valid MCP‑related credentials, representing 8.8% of our findings." GitGuardian doesn't claim causation, but the numbers justify pre-commit scanning.\[7\]

## 1. Threat Model for an AI Coding Agent

These are the five ways secrets escape, roughly in order of likelihood for a solo developer:

| Vector | How it happens | Primary control |
|---|---|---|
| **Context leakage** | Agent reads `.env`, runs `env`/`printenv`, `cat ~/.aws/credentials`, `gh auth token`, `docker inspect`, or tails logs containing DSNs. The value lands in the model context, the API request, and the local transcript. | Sandbox credential deny/mask, Read denies, env scrub, keep secrets out of env |
| **Commit leakage** | Agent hardcodes a key "to get the test passing," commits a generated `.env`, or writes config with credentials inline. | Pre-commit gitleaks, push protection, `.gitignore`, review |
| **Prompt-injection exfiltration** | Untrusted content (repo files, issues/PR text, web pages, MCP tool output) instructs the agent to read secrets and send them out via curl, DNS, a PR comment, or a covert channel such as Hugging Face download counters. | Sandbox network allowlist, no secrets in reach, untrusted-input hygiene\[8\] |
| **Ambient authority** | Agent runs `aws`, `gh`, `terraform`, `psql` with *your* full credentials, so a mistaken or injected command does real damage. | Least-privilege, short-lived, separate accounts/roles |
| **Retention** | Transcripts stored in plaintext locally (30 days default) and server-side per account type. Backups and dotfile sync can copy `~/.claude`. | `cleanupPeriodDays`, scanning, rotation, disk encryption |

The key point: **anything the agent can read, a successful prompt injection can read.** Claude Code's security page states plainly that "no system is completely immune to all attacks" and recommends VMs "especially when interacting with external web services."\[9\] Plan for injection, not just for mistakes.

## 2. Claude Code Built-in Controls (Official)

### 2.1 Permission rules: what they do and don't do

Rules are evaluated deny → ask → allow, the first match wins, and "an allow rule can't carve an exception out of a deny rule." A `Read` deny also blocks Edit and Write on the same path (but not NotebookEdit).\[10\] It applies to "file commands Claude Code recognizes in Bash, such as `cat`, `head`, `tail`, `sed`, and `tee`," and to redirection targets. Symlinks are checked against both the requested path and the resolved target.

**Documented limits that matter for secrets:**
- Read/Edit denies "don't apply to a command that reads files without naming them, such as `grep -r pattern .`... or to arbitrary subprocesses that read or write files indirectly, like a Python or Node script."
- Bash deny rules match command text: `Bash(curl *)` doesn't stop `/usr/bin/curl` or `sh -c 'curl ...'`. Anthropic's own words: a deny rule "isn't a security boundary around the program."
- `.claudeignore` "has no effect." Move its entries into Read deny rules.\[11\]\[12\]
- **Anchoring gotcha:** in `~/.claude/settings.json`, `Read(/secrets/**)` resolves to `~/.claude/secrets/**`. Use `~/` or `//` (absolute) in user settings.\[11\]\[13\]
- Built-in read-only commands (`cat`, `grep`, `ls`, read-only `git`, etc.) run without a prompt in every mode. `ps` only prompts when an argument "could print environment variables," such as `ps auxe` (dashed forms checked in v2.1.290+).
- Instructions in CLAUDE.md "don't change what Claude Code allows." Permission rules are enforced by the client, not the model.

**Example user-level baseline** (`~/.claude/settings.json`, so it applies to every project):

```json
{
  "permissions": {
    "deny": [
      "Read(.env)",
      "Read(.env.*)",
      "Read(!.env.example)",
      "Read(**/*.pem)",
      "Read(**/*.key)",
      "Read(~/.aws/**)",
      "Read(~/.ssh/**)",
      "Read(~/.config/gh/**)",
      "Read(~/.docker/config.json)",
      "Read(~/.netrc)",
      "Read(~/.pgpass)",
      "Read(~/.config/op/**)",
      "Bash(printenv *)",
      "Bash(env)",
      "Bash(gh auth token *)",
      "Bash(aws configure export-credentials *)",
      "Bash(aws configure get *)",
      "Bash(op read *)",
      "Bash(security find-generic-password *)"
    ],
    "ask": [
      "Bash(git push *)",
      "Bash(dangerouslyDisableSandbox:true)",
      "Bash(aws *)",
      "Bash(gh *)"
    ],
    "disableBypassPermissionsMode": "disable"
  }
}
```

Notes on this example. Bare-name `Read(.env)` matches at any depth under the current directory, and the `!` carve-out only works within the same settings file and after the rule it negates. `Bash(env)` only matches the bare command (there's no `*`), and `env FOO=1 cmd` won't match, which is fine. The `aws`/`gh` ask rules are a judgment call: noisy, but they put every cloud/GitHub mutation in front of you. The `Bash(dangerouslyDisableSandbox:true)` ask rule makes unsandboxed retries prompt "in auto mode and `bypassPermissions` mode too."\[1\]

### 2.2 Sandbox: the actual boundary for shell commands

The sandbox uses Seatbelt on macOS and bubblewrap plus a network namespace on Linux/WSL2. It confines *Bash/PowerShell/Monitor commands and their children*. Network traffic goes through a local proxy with an allowlist that "start[s] empty."\[1\] Anthropic's engineering post explains why you need both layers: "Without network isolation, a compromised agent could exfiltrate sensitive files like SSH keys; without filesystem isolation, a compromised agent could easily escape the sandbox and gain network access."\[14\]

**Recommended user-level sandbox block** (merge into the same `~/.claude/settings.json`):

```json
{
  "env": {
    "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB": "1"
  },
  "sandbox": {
    "enabled": true,
    "allowUnsandboxedCommands": false,
    "failIfUnavailable": true,
    "network": {
      "allowedDomains": ["github.com", "*.github.com", "proxy.golang.org", "sum.golang.org", "repo.packagist.org", "*.packagist.org"]
    },
    "credentials": {
      "files": [
        { "path": "~/.aws", "mode": "deny" },
        { "path": "~/.ssh", "mode": "deny" },
        { "path": "~/.config/gh", "mode": "deny" },
        { "path": "~/.docker/config.json", "mode": "deny" },
        { "path": "~/.netrc", "mode": "deny" },
        { "path": "~/.pgpass", "mode": "deny" }
      ],
      "envVars": [
        { "name": "GITHUB_TOKEN", "mode": "deny" },
        { "name": "GH_TOKEN", "mode": "deny" },
        { "name": "AWS_SECRET_ACCESS_KEY", "mode": "deny" },
        { "name": "AWS_SESSION_TOKEN", "mode": "deny" },
        { "name": "DATABASE_URL", "mode": "deny" }
      ]
    }
  },
  "cleanupPeriodDays": 14
}
```

What the official docs say about these settings:
- **There's no built-in credential deny list**: "only the files and variables you list are restricted." Deny entries merge across scopes and "no scope can remove one that another scope added."\[1\]
- `allowUnsandboxedCommands: false` ("strict sandbox mode") disables the `dangerouslyDisableSandbox` retry. If you set it in user settings, managed settings, or `--settings`, a project's `true` can't override it (before v2.1.285, a project's `true` *did* override a user `false`).\[1\]
- `failIfUnavailable: true` stops the silent fallback. By default, if the sandbox can't start, "Claude Code runs commands without sandboxing."\[1\]
- `excludedCommands` runs matching commands with full access. A pattern like `docker compose *` lets Claude "write that file and then run it outside the sandbox." Keep it empty or narrow.\[1\]
- Repo files can't switch off filesystem isolation (`filesystem.disabled` is ignored in `.claude/settings*.json`), and protected paths (`.claude/`, `.mcp.json`, shell rc files, `.git/hooks`, `~/.claude`) stay write-denied inside the sandbox.\[1\]
- `ssh`, most database drivers, and anything non-HTTP that ignores proxy variables "can't connect, even to an allowed host," and UDP/QUIC/ICMP can't leave at all.\[1\] That blocks a lot of exfiltration, but it also means `git push` over SSH and `psql` to your homelab DB fail inside the sandbox. Use HTTPS remotes, or run those commands yourself.
- For a stricter posture, `permissions.blockReadsOutsideWorkingDirectories` removes sandboxed read access to your home directory instead of listing paths one by one.\[1\]

**Masking: "use without seeing" (official, recent, version-dependent).** Instead of `deny`, `"mode": "mask"` shows commands a sentinel and has the proxy inject the real value only toward `injectHosts`:\[1\]

```json
{
  "sandbox": {
    "enabled": true,
    "network": {
      "tlsTerminate": {},
      "allowedDomains": ["*.github.com"]
    },
    "credentials": {
      "envVars": [
        { "name": "GH_TOKEN", "mode": "mask", "injectHosts": ["api.github.com"] }
      ],
      "files": [
        {
          "path": "~/.config/gh/hosts.yml",
          "mode": "mask",
          "extract": "oauth_token:\\s*(\\S+)",
          "injectHosts": ["api.github.com"]
        }
      ]
    }
  }
}
```

Trade-offs, all from the docs:
- **TLS termination is required.** Without it, "masking fails without exposing anything," because the sentinel reaches the server and auth fails. `claude doctor` warns about this.\[1\]
- **AWS works too, with limits.** Mask `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` together and the proxy re-signs SigV4 (v2.1.221+). Streaming uploads, presigned URLs, and SigV4A can't be re-signed.\[1\]
- **On macOS, file masks behave as deny.** Tools that authenticate from that file won't work in the sandbox. Linux/WSL2 gets a sentinel copy.\[1\]
- **A non-matching `extract` leaves the file readable.** With the default `onExtractNoMatch: warn`, a pattern that matches nothing "skips the entry, so sandboxed commands can read the real file unmasked." Use `deny` if you aren't sure the pattern matches.\[1\]
- Mask entries and `tlsTerminate` are ignored if they come from a repository's settings files,\[1\] which is the right call, since a malicious repo could otherwise route your token to its own host.

### 2.3 Environment scrubbing

`CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1` strips credentials from Bash, hook, and stdio MCP subprocess environments while "the Claude Code process keeps the credentials for its own API calls."\[2\] Per the official env-vars page, it "recognizes a credential by its variable name or its value."\[2\]\[15\] `ANTHROPIC_API_KEY` and `AWS_SECRET_ACCESS_KEY` are removed, `NPM_TOKEN` and `DB_PASSWORD` are removed "because the name looks like a credential," and a `DATABASE_URL` containing a password is removed "because the value looks like a credential." But **`GITHUB_TOKEN`, `GH_TOKEN`, `GH_ENTERPRISE_TOKEN`, and `GITHUB_ENTERPRISE_TOKEN` are left in place**\[16\] "so that gh and scripts that call the GitHub API keep working," as are proxy URLs with embedded credentials and "a secret whose variable name and value don't look like a credential."\[17\] On Linux it also runs Bash in an isolated PID namespace "so they can't read host process environments through /proc."\[1\] A docs copy notes that before v2.1.251 the scrub only removed `ANTHROPIC_API_KEY` and `AWS_SECRET_ACCESS_KEY`.\[2\] I couldn't confirm whether `AWS_SESSION_TOKEN` is covered, which is why the example above denies it explicitly. Bottom line: the scrub is a good default, but pair it with explicit `sandbox.credentials` entries for GitHub tokens.

### 2.4 PreToolUse hooks: a deterministic tripwire

A PreToolUse hook gets the tool call as JSON on stdin. Exit code 2 blocks the call and returns stderr to Claude. Alternatively, exit 0 and print `hookSpecificOutput.permissionDecision: "deny"`.\[18\] A hook deny is enforced even in `bypassPermissions` mode.\[19\] Exit 1, a crash, or a timeout lets the call through unless the hook is configured to fail closed (the hooks reference describes a `"block"` on-failure setting that "does what exit code 2 does").\[20\]\[21\] Hooks run **outside the sandbox with your full privileges**, so keep them simple and keep them out of repo-writable paths.\[1\]

`~/.claude/hooks/secret-guard.sh`:

```bash
#!/usr/bin/env bash
# PreToolUse tripwire for credential access. NOT a security boundary:
# obfuscated commands (base64, variables, interpreters) can evade regexes.
set -uo pipefail
input="$(cat)" || { echo "secret-guard: cannot read hook input" >&2; exit 2; }
tool="$(jq -r '.tool_name // empty' <<<"$input")"
case "$tool" in
  Bash)               subject="$(jq -r '.tool_input.command // empty' <<<"$input")" ;;
  Read|Edit|Write)    subject="$(jq -r '.tool_input.file_path // empty' <<<"$input")" ;;
  Grep|Glob)          subject="$(jq -r '.tool_input.path // empty' <<<"$input")" ;;
  *)                  exit 0 ;;
esac
deny_re='(^|[;&|[:space:]])(printenv|env)([[:space:]]*($|[|>;&]))|/proc/[^[:space:]]*/environ|gh[[:space:]]+auth[[:space:]]+token|aws[[:space:]]+configure[[:space:]]+(get|export-credentials)|aws-vault[[:space:]]+exec[^|]*--[[:space:]]*env|op[[:space:]]+(read|inject)|\.aws/credentials|\.ssh/id_|\.config/gh/hosts\.yml|\.pgpass|\.netrc|security[[:space:]]+find-generic-password'
if grep -Eq -- "$deny_re" <<<"$subject"; then
  echo "secret-guard: blocked a credential-access pattern. Ask the user to run it, or use an approved wrapper in ~/bin." >&2
  exit 2
fi
exit 0
```

Register it in `~/.claude/settings.json`:

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash|Read|Edit|Write|Grep|Glob",
        "hooks": [
          { "type": "command", "command": "~/.claude/hooks/secret-guard.sh" }
        ]
      }
    ]
  }
}
```

Test it without Claude: `echo '{"tool_name":"Bash","tool_input":{"command":"gh auth token"}}' | ~/.claude/hooks/secret-guard.sh; echo $?` should print the message and `2`. Hooks can also *rewrite* input through `updatedInput`. Anthropic's Claude Academy course shows a hook that replaces live-looking `sk_live_` keys in a command with `REDACTED`.\[22\] I found no documented general way to redact *output* after a built-in tool has already run, so treat hooks as pre-execution gates. Anthropic also recommends `ConfigChange` hooks to "audit or block settings changes during sessions."\[9\]

### 2.5 Where secrets must never live

- **`CLAUDE.md` / `CLAUDE.local.md`**: these go into model context every session. Never put secrets in them. Describe *how* to get credentials ("run `./bin/with-dev-db`"), never the values.
- **`.claude/settings.json`** is committed, and **`.claude/settings.local.json`** is gitignored but still plaintext. The `env` block is especially risky: the settings reference warns that values there "are plain text in the settings file and reach every subprocess Claude Code starts."\[23\]
- **`.mcp.json`**: use environment-variable expansion or a secret-manager-backed launcher instead of inline tokens (GitGuardian's MCP-config numbers above show how often inline tokens leak).
- **`apiKeyHelper`** (and `awsAuthRefresh`, `awsCredentialExport`, `gcpAuthRefresh`) are the official way to fetch the *Claude API/Bedrock* credential from a command,\[24\] e.g. `"apiKeyHelper": "~/bin/anthropic-key"` wrapping `op read` or `vault kv get`. These helpers run outside the sandbox with full access,\[1\] and they are shell commands, so anything that can set them can run code. Anthropic reads them "from the highest-priority source only," so set them in user or managed settings.\[23\]
- **Claude's own login**: stored in the macOS Keychain, or in a `0600` file on Linux.\[9\] The sandbox write-protects `~/.claude/.credentials.json`.\[1\]

**Managed settings for a solo developer.** Managed settings take top priority and can't be overridden by project files. Even on a personal machine, a root-owned managed settings file (e.g. `/etc/claude-code/managed-settings.json` on Linux) is a cheap way to make your deny rules and sandbox config survive a hostile repo's `.claude/settings.json`. When managed settings list a `credentials.files` deny entry, only managed settings can disable filesystem isolation.\[1\]

### 2.6 Known limitations and bypass classes (summary)

| Control | Bypass / gap | Mitigation |
|---|---|---|
| Read deny | Scripts/interpreters, `grep -r`, tools reading indirectly | Sandbox `credentials` deny |
| Bash deny | Absolute paths, `sh -c`, quoting (`git 'push'`), variables | Sandbox + hooks + least privilege |
| Sandbox | File tools, MCP servers, hooks, `apiKeyHelper`, `!` shell-mode commands, `excludedCommands` run outside | Permission rules for tools, container/VM for whole process |
| Sandbox network | Pre-approved domains can become covert channels (see CVE-2026-54316 on Hugging Face) | Minimal `allowedDomains`, `strictAllowlist` |
| Env scrub | Leaves GitHub tokens, proxy creds, unrecognizable names | Explicit `credentials.envVars` deny/mask |
| Hooks | Regex evasion, fail-open on crash | Treat as tripwire, fail-closed setting |
| Trust dialog | `claude -p` shows neither the trust nor the MCP approval prompt | Don't run `-p` in untrusted repos\[9\] |

## 3. Patterns for Using Credentials Without Seeing Them

The general principle: **Claude's process environment should contain no long-lived secrets.** Secrets should appear only in the specific child process that needs them, ideally scoped and short-lived.

| Pattern | How | Trade-offs |
|---|---|---|
| **Sandbox mask** (official) | `credentials.envVars`/`files` with `mode: mask` + `injectHosts` | Best "never see" story. Requires `tlsTerminate`, recent version, HTTP-only, file masks are deny on macOS |
| **Secret-manager injection** (1Password `op run`, Doppler `doppler run`, Infisical `infisical run`, Vault Agent, sops+age) | Wrap specific commands: `op run --env-file=.env.tpl -- go test ./...` | `.env.tpl` with `op://` references is safe to commit. If the agent can run `op run -- env`, it sees everything, so deny `op` broadly and allow specific wrappers. 1Password's desktop integration adds biometric approval per session |
| **Wrapper scripts outside the repo** | `~/bin/deploy-staging` fetches creds and runs the task, with an allow rule like `Bash(~/bin/deploy-staging *)` | Agent can't edit wrappers outside its write scope. Make sure wrappers don't echo secrets and that errors don't dump env |
| **1Password Environments plugin** (vendor) | MCP server that "never returns secret values... to the agent," just names; can mount an Environment as `.env` | Beta. A mounted `.env` is still readable unless denied |
| **AWS short-lived creds** | IAM Identity Center profile (`aws sso login`), `aws-vault exec dev-readonly -- <cmd>`, or `AssumeRole` with session policy/duration | Expire in hours. Still "broad while they last," so scope to a sandbox account and read-only/boundary role |
| **Fine-grained GitHub PAT / GitHub App token** | Read-only PAT for `gh` in agent sessions; write token behind a wrapper or `sudo` boundary | Fine-grained PATs can't use the Checks API (`gh run watch`). App installation tokens are short-lived |
| **Server-side credential holders** (MCP server or local API proxy holding the token) | Agent calls a tool, the server holds the key | Good isolation if the server runs as a different user. MCP servers run outside the sandbox with full access, so audit them |
| **Dev container / VM / microVM** | Anthropic's reference devcontainer with a default-deny firewall, or a homelab VM | Strongest blast-radius cap. Anthropic warns that with skip-permissions, a container still doesn't stop exfiltration of "anything reachable inside it," including `~/.claude` credentials. Mount only what's needed |

**Concrete solo-dev recipes (Go/PHP, homelab):**

- **App secrets (Laravel `.env`, Go config):** commit `.env.tpl` with `op://Dev/...` references, run `op run --env-file=.env.tpl -- php artisan test` or `-- go test ./...` through a wrapper, and deny Read on the resolved `.env`. Claude Code never loads a project `.env` on its own,\[15\] but anything that writes one (a mounted Environment, `op inject`) creates a readable file.
- **AWS:** create an `agent-dev` profile in a separate sandbox account using a permission set or role with a permissions boundary and a 1-hour session, and launch `aws-vault exec agent-dev -- claude` only for sessions that need AWS. Better still, keep AWS out of Claude's environment entirely and run `aws-vault exec prod -- terraform apply` yourself. For Bedrock as the model provider, use `awsAuthRefresh: "aws sso login --profile bedrock"` rather than static keys; Claude runs `GetCallerIdentity` before refreshing.\[25\]
- **GitHub:** `gh auth logout`, then log in with a fine-grained PAT limited to Contents:read and Metadata:read on the repos you're working on. Keep a write-capable token in the keychain behind a `ghw` wrapper you run yourself. Matthew Honnibal's March 2026 write-up on honnibal.dev describes this setup ("a read/write token in my OSX keychain" behind `gitw`/`ghw` wrapper scripts that require `sudo`), so the agent can't read the wrapper's environment. Push over HTTPS from your own terminal.
- **Databases:** give the agent a local containerized DB with throwaway credentials. For anything real, use a read-only role on a replica, injected per command. Never a production superuser DSN in the environment.

## 4. GitHub Actions and `anthropics/claude-code-action`

**Authentication, in order of preference:**
1. **Anthropic workload identity federation**: register GitHub's OIDC issuer in the Claude Console, create a federation rule matched to `repo:owner/repo:`, and pass `anthropic_federation_rule_id`.\[26\] No stored API key.
2. **Bedrock / Vertex via OIDC**: `aws-actions/configure-aws-credentials` with `role-to-assume`, then `use_bedrock: "true"`.\[27\] Scope the IAM role trust to your repo's `sub` claim and its policy to `bedrock:InvokeModel*` on specific model ARNs.
3. **Stored secret**: `anthropic_api_key: ${{ secrets.ANTHROPIC_API_KEY }}`. Never inline it (the action's security doc shows the `sk-ant-...` anti-pattern).\[28\] Prefer an API key over `CLAUDE_CODE_OAUTH_TOKEN` for anything shared, since the OAuth token is tied to one person's subscription.\[29\]

**Hardened workflow skeleton:**

```yaml
name: claude
on:
  issue_comment:
    types: [created]
  pull_request_review_comment:
    types: [created]
jobs:
  claude:
    if: contains(github.event.comment.body, '@claude')
    runs-on: ubuntu-latest
    permissions:
      contents: write
      pull-requests: write
      issues: write
      id-token: write   # needed for GitHub App auth and for OIDC
    steps:
      - uses: actions/checkout@<full-sha>          # base ref; no `ref:` to PR head
      - uses: aws-actions/configure-aws-credentials@<full-sha>
        with:
          role-to-assume: ${{ secrets.AWS_ROLE_TO_ASSUME }}
          aws-region: us-west-2
      - uses: anthropics/claude-code-action@<full-sha>   # pin; v1.0.94 or later
        with:
          use_bedrock: "true"
          claude_args: '--model us.anthropic.claude-sonnet-4-6 --allowedTools "Bash(go test *),Bash(go vet *)"'
```

**Rules that follow from the action's security doc and recent incidents:**
- **Write-access gate.** By default only users with write access can trigger the action. `allowed_non_write_users` is "a significant security risk" for "extremely limited permissions" only. When it's set, the action auto-enables the subprocess scrub,\[30\] and you must pass `github_token: ${{ secrets.GITHUB_TOKEN }}`, never a PAT, because "a static token... could be partially or fully recovered over time via prompt injection."\[28\]
- **`allowed_bots: '*'` on public repos** lets "any such App... invoke this action with a prompt it controls." Use an explicit list.\[28\]
- **`pull_request_target` / `workflow_run`** "execute with the base repository's secrets." "Do not check out an untrusted ref into the workspace root before this action." If you need PR files, check out the head into a subdirectory and pass `--add-dir`. The action restores `.claude/`, `.mcp.json`, `CLAUDE.md`, `.husky/` and similar paths from the base branch, but `package.json`, `Makefile`, `composer.json` and the like stay PR-controlled. Hooks or `apiKeyHelper` that call `npm run`/`make` therefore execute PR-supplied code.\[28\]
- **Never interpolate `${{ github.event.pull_request.title }}`/`.body` into a prompt or `run:` line.** That is exactly how "Comment and Control" worked.\[31\] Use `include_comments_by_actor` on public repos to allowlist whose comments reach Claude.\[28\]
- **Keep `show_full_output` off.** It dumps tool outputs (`env`, file reads) into logs that are "publicly visible in GitHub Actions for public repositories," and it turns on automatically with `ACTIONS_STEP_DEBUG`.\[28\]
- **Pin by SHA and minimize `permissions:` per job.** Commits pushed with the default `GITHUB_TOKEN` don't trigger CI, which is why the action defaults to the Claude GitHub App identity.\[32\] If your organization wants only the three permissions the action actually uses (Contents, Issues, Pull requests), create a custom GitHub App.\[33\]

## 5. Detection and Safety Nets

**Pre-commit scanning (community/standard tooling):**

```yaml
# .pre-commit-config.yaml
repos:
  - repo: https://github.com/gitleaks/gitleaks
    rev: v8.30.1   # pin; check current release
    hooks:
      - id: gitleaks
```

Run `pre-commit install`. The hook scans only staged changes.\[34\] Because Claude can run `git commit --no-verify`, add an ask or deny rule for `Bash(git commit *--no-verify*)`, and back it up server-side: GitHub **push protection** blocks known token formats at push time (private repos need GitHub Secret Protection).\[35\] Add `gitleaks/gitleaks-action` or TruffleHog in CI for full-history scans. TruffleHog's verification step tells you whether a found key is live.

**`.gitignore` hygiene:** `.env`, `.env.*`, `!.env.example`, `*.pem`, `*.key`, `auth.json` (Composer), `.claude/settings.local.json` (Claude adds this to your global gitignore when it writes it), `CLAUDE.local.md`.

**Audit and clean transcripts:**

```bash
# Where the data lives
ls ~/.claude/projects/*/ ~/.claude/history.jsonl ~/.claude/file-history ~/.claude/debug 2>/dev/null | head
# Scan everything Claude has stored locally
gitleaks dir ~/.claude --redact          # older gitleaks: gitleaks detect --no-git -s ~/.claude
trufflehog filesystem ~/.claude --only-verified
```

Set `cleanupPeriodDays` low (minimum 1; `0` is now rejected).\[36\] Prune `~/.claude/debug` and `~/.claude/file-history` by hand.\[37\] Exclude `~/.claude` from dotfile sync and unencrypted backups. Community guides mention `CLAUDE_CODE_SKIP_PROMPT_HISTORY`, `claude -p --no-session-persistence`, and a `claude purge` command (reported as v2.1.288+);\[6\]\[38\] check these against `claude --help` for your version.

**Rotation policy:** if a secret appeared in a transcript, in a tool output, or in a commit (even one that was amended away), **rotate it.** Deleting the transcript doesn't recall the copy sent to the API under your account's retention terms, and git history and forks keep their copies.

## 6. Incidents and Research: What Happened and What Follows

| Date / ID | What happened | Fixed in | Lesson |
|---|---|---|---|
| CVE-2025-55284 (Embrace The Red) | Prompt injection exfiltrated data through DNS lookups from commands that ran without a prompt (CVSS 7.1) | Claude Code 1.0.4 | "Read-only" auto-approved commands can still talk to the network. Network isolation matters\[39\] |
| Hooks pre-trust RCE (Check Point, no CVE) | Repo `.claude/settings.json` hooks ran before the trust dialog | 1.0.87\[40\] | Opening an untrusted repo was code execution |
| CVE-2025-59536 (Check Point) | `enableAllProjectMcpServers`/`enabledMcpjsonServers` in repo config auto-started MCP servers before consent | 1.0.111\[40\] | Never auto-approve project MCP servers\[41\] |
| CVE-2026-21852 (Check Point) | Repo settings set `ANTHROPIC_BASE_URL` to an attacker host; Claude sent API requests, including the key, before the trust prompt\[42\] | 2.0.65 | Any setting that controls where credentials go is security-critical\[43\]\[44\] |
| "Comment and Control" (Aonan Guan with Zhengyu Liu and Gavin Zhong of Johns Hopkins University, published April 15, 2026; accepted at ACM CCS 2026) | PR title injection made Claude Code Security Review leak `ANTHROPIC_API_KEY`/`GITHUB_TOKEN`; same class hit Gemini CLI Action and Copilot Agent | Per Guan's blog, Anthropic added `--disallowed-tools 'Bash(ps:*)'` to block `ps` and updated its docs. It accepted the report at CVSS 9.3, raised it to 9.4 on 2025-11-25, and changed it to "None" on 2026-04-20 ($100 bounty), saying the action "is not designed to be hardened against prompt injection." Google paid a $1,337 bounty for the Gemini variant | Untrusted text + secrets in the same job = exfiltration. Treat CI agents as un-hardened |
| GMO Flatt Security (RyotaK, reported Jan 2026) | Permission-check flaw plus the example triage workflow's `allowed_non_write_users: "*"` let any GitHub user drive Claude | claude-code-action v1.0.94\[45\] | Audit workflows for wildcards |
| Microsoft Threat Intelligence (disclosed June 5, 2026) | Read tool wasn't covered by the Bash env scrub and could read `/proc/self/environ`, exposing runner secrets; payload trimmed the key to dodge GitHub secret scanning | Claude Code 2.1.128 (May 5, 2026)\[46\]\[47\]\[48\] | File tools sit outside the sandbox; scrubbing one channel isn't enough |
| CVE-2026-54316 (GHSA-fg94-h982-f3mm, Novee) | `huggingface.co` was a pre-approved WebFetch host, so attacker repo file fetches became a covert exfil channel via download counters | 2.1.163 (affected ≥0.2.54) | Anthropic rated it Moderate (CVSS v4 6.0); NVD scored it 9.1. Any allowlisted host can be an exfil channel\[49\]\[50\]\[51\] |
| CVE-2026-35022 (Phoenix Security) | Claimed shell injection via `apiKeyHelper`/`awsAuthRefresh`/`awsCredentialExport` values | Third parties claim fixed after 2.1.91 | **Disputed**: assigned by VulnCheck, no Anthropic advisory found, and OSV shows it withdrawn on 2026-11-17. The lesson stands anyway: credential helpers are shell commands; protect who can set them\[52\]\[53\]\[54\] |
| GitGuardian Secrets Sprawl 2026 | 3.2% leak rate in Claude Code co-authored commits vs a 1.5% baseline across 1.94 billion public commits (falling to roughly the human baseline by December 2025); 24,008 secrets in MCP configs, 2,117 of them valid | n/a | Scan before commit; keep tokens out of MCP config |

Across these incidents the agent itself was rarely "hacked." What happened every time is that **it ran with secrets in reach and read attacker-controlled text.** The most effective fix is to reduce what's reachable. Better detection of malicious instructions helps much less.

## Recommendations

**For your setup (solo, Go/PHP, homelab, heavy CLI use), in order of value per effort:**

1. **This week:** update, apply the user-level `permissions` + `sandbox` + `env` scrub config above (moving it to a root-owned managed settings file if you want repo-proof enforcement), add the secret-guard hook, install gitleaks pre-commit globally (e.g. via a `core.hooksPath` template), enable push protection, scan `~/.claude`, and rotate anything found.
2. **Next:** move app secrets to `op://` templates or your homelab Vault/Infisical and run commands through wrappers. Swap `gh`'s login for a read-only fine-grained PAT. Create a sandbox AWS account or role for agent work and stop launching `claude` from a shell holding production keys.
3. **When you want autonomy** (auto mode or long unattended runs): run Claude Code inside a homelab VM or the reference devcontainer with an egress allowlist and only that project mounted. That is the only configuration where Anthropic endorses `bypassPermissions`.\[55\]
4. **Try masking** once you're on a recent build: start with `GH_TOKEN` masked to `api.github.com` on Linux. It's the cleanest official answer to "use without seeing," but it's new, version-gated, and depends on the proxy's TLS interception.
5. **CI:** OIDC/federation, base-ref checkout, write-access gate, SHA pinning, no full output. If a public repo needs Claude on fork PRs or issues from strangers, give that job read-only permissions and no cloud credentials.

## Caveats

- **Version sensitivity is high.** Many behaviors cited here are tied to specific 2.1.x builds (scrub expansion at v2.1.251, AWS re-signing at v2.1.221, strict-sandbox precedence at v2.1.285, `ps e` checks at v2.1.290). The docs change frequently. Run `claude doctor` and `/sandbox` → Config to see what your build actually enforces.
- **Some sources are secondary.** CVE details from aggregators were cross-checked against Check Point, Microsoft, GitHub advisories, and OSV where possible. The "Comment and Control" severity history comes from the researcher's own blog rather than an Anthropic advisory, the `restrict_untrusted_prs` default comes from secondary write-ups, and CVE-2026-35022 is disputed/withdrawn.
- **Community patterns are not Anthropic guarantees.** The `op run`, `aws-vault`, wrapper, and `sudo`-boundary patterns are sound security engineering but not official Claude Code features. The hook regex is deliberately a tripwire and can be bypassed by obfuscation.
- **No configuration makes prompt injection impossible.** Anthropic says so directly.\[9\] Design so that a fully compromised session can reach only short-lived, low-privilege, sandbox-account credentials.

## Sources

1. [Configure the sandboxed Bash tool - Claude Code Docs](https://code.claude.com/docs/en/sandboxing)
2. [claude-code-docs/docs/env-vars.md at main · bartvanhoey/claude-code-docs · GitHub](https://github.com/bartvanhoey/claude-code-docs/blob/main/docs/env-vars.md)
3. [Gitleaks Pre-Commit Hooks Stop Leaks Before Push](https://www.elegantsoftwaresolutions.com/blog/gitleaks-pre-commit-hooks-stop-leaks-before-push)
4. [sandboxing - Diff Report - Boyuan Chen](http://www.chenboyuan.com/claude-code-doc-monitor/2026/03/23/claude-code/sandboxing.html)
5. [Data usage - Claude Code Docs](https://code.claude.com/docs/en/data-usage)
6. [Claude Code Privacy Settings 2026: Every Env Var and Opt-Out](https://www.getvoibe.com/resources/claude-code-privacy-settings/)
7. [GitGuardian Secrets Sprawl 2026: AI Agent Commits, MCP Configs](https://www.matthewswong.com/en/blog/gitguardian-secrets-sprawl-2026-ai-agent-commits/)
8. [CVE-2026-54316: Claude Code: Out-of-Band Data Exfiltration via Pre-Approved HuggingFace Domain in WebFetch](https://exploit-intel.com/vuln/CVE-2026-54316)
9. <https://code.claude.com/docs/en/security>
10. [Stop Claude Code reading your .env with a Read deny rule - DEV Community](https://dev.to/aicoding-guide/stop-claude-code-reading-your-env-with-a-read-deny-rule-5f16)
11. [Configure permissions - Claude Code Docs](https://code.claude.com/docs/en/permissions)
12. [How to stop Claude Code from reading secrets and .env files](https://nirmata.com/2026/10/27/how-to-stop-claude-code-from-reading-secrets-and-env-files/)
13. [Keep Claude Code away from .env files with Read deny rules](https://safeguard.sh/resources/blog/keep-claude-code-away-from-env-files-read-deny-rules)
14. [Engineering at Anthropic](https://anthropic.com/engineering/claude-code-sandboxing)
15. [Claude Code environment variables and .env files](https://dopbase.com/blog/claude-code-environment-variables)
16. [Claude Code Environment Variables: Scopes, Reference, Drill](https://automater.ai/intel/claude-code-environment-variables)
17. [Environment variables - Claude Code Docs](https://code.claude.com/docs/en/env-vars)
18. [Claude Code Hooks: Complete Guide with 11 Copy-Paste Examples](https://devhunt.org/blog/claude-code-hooks)
19. [Claude Code hooks: events, exit codes, and blocking](https://continuumcode.ai/guides/claude-code-hooks/)
20. [Hooks reference - Claude Code Docs](https://code.claude.com/docs/en/hooks)
21. [Claude Code Security: Permissions, Hooks, and Guardrails](https://cordum.io/blog/claude-code-security)
22. [Hooks · Claude Code in action · Claude Academy](https://academy.claude.com/courses/claude-code-in-action/hooks)
23. [All settings - Claude Code Docs](https://code.claude.com/docs/en/settings-reference)
24. [Claude Code settings.json: Copy-Paste Templates for env, model, auth & More — Vincent's Blog](https://blog.vincentqiao.com/en/posts/claude-code-settings-misc/)
25. [Claude Code on Amazon Bedrock - Claude Code Docs](https://code.claude.com/docs/en/amazon-bedrock)
26. [claude-code-action/docs/setup.md at main · anthropics/claude-code-action · GitHub](https://github.com/anthropics/claude-code-action/blob/main/docs/setup.md)
27. [Set up the Claude Code GitHub Action properly - DEV Community](https://dev.to/kalemi/set-up-the-claude-code-github-action-properly-342c)
28. [claude-code-action/docs/security.md at main · anthropics/claude-code-action](https://github.com/anthropics/claude-code-action/blob/main/docs/security.md)
29. [Claude Code GitHub Actions: Permissions and Security - DEV Community](https://dev.to/amareswer/claude-code-github-actions-permissions-and-security-3ejc)
30. [anthropics/claude-code-action v1.0.77 on GitHub](https://newreleases.io/project/github/anthropics/claude-code-action/release/v1.0.77)
31. [Comment and Control: One PR Title Drained Their Anthropic Bill](https://ship-safe.co/blog/comment-and-control-pr-injection)
32. [Hardening Claude Code in GitHub Actions: SHA Pins and Permissions](https://claudeskillsgithub.com/blog/claude-code-github-actions-hardening)
33. [Claude Code GitHub Actions - Claude Code Docs](https://code.claude.com/docs/en/github-actions)
34. [Gitleaks Pre-commit Hook and CI Setup](https://www.kunalganglani.com/blog/gitleaks-pre-commit-ci-setup)
35. [How to Stop Secrets Leaking Into Git: Gitleaks, Pre-commit, CI (2026) · Ajay Kumar](https://www.ajayk.sh/blog/secret-scanning-gitleaks-pre-commit-guide/)
36. [How do I keep Claude Code conversations longer than 30 days? — claude/for](https://claude-for.com/guides/how-do-i-keep-claude-code-conversations-longer-than-30-days)
37. [Claude Code is quietly eating your disk — what's in \~/.claude, what's safe to delete, and the one setting that caps it · bestagent.dev](https://bestagent.dev/claude-code-disk-usage-cleanup/)
38. [Where Claude Code and Codex Store Session Transcripts, and How to Keep Secrets Out of Them - Vincent Schmalbach](https://www.vincentschmalbach.com/where-claude-code-and-codex-store-session-transcripts-and-how-to-keep-secrets-out-of-them/)
39. [Claude Code agent allowed data exfiltration via DNS requests](https://vibegraveyard.ai/story/claude-code-dns-data-exfiltration/)
40. [3 Security Flaws in Claude Code Let Attackers Run Code and Steal API Keys — Before the Trust Prompt Even Appears](https://ccleaks.com/news/claude-code-cve-rce-credential-theft)
41. [Claude Code Vulnerabilities: CVE-2025-59536 & CVE-2026-21852 - Threat Landscape Blog](https://threatlandscape.io/blog/analyzing-cve-2025-59536-cve-2026-21852-agent-configuration-risks)
42. [Claude Code Vulnerabilities Enable RCE and API Key Theft via Malicious Repos](https://vpncentral.com/claude-code-vulnerabilities-enable-rce-and-api-key-theft-via-malicious-repos/)
43. [Claude Code Prompt Injection: Vulnerabilities and Defenses](https://www.getmaxim.ai/articles/claude-code-prompt-injection/)
44. [Claude Code Leaks Data via Malicious Environment Configuration Before Trust Confirmation · CVE-2026-21852 · GitHub Advisory Database · GitHub](https://github.com/advisories/GHSA-jh7p-qr78-84p7)
45. [Claude Code GitHub Action Had a Supply Chain Flaw: What Happened, What's Fixed, and How to Harden Your CI/CD — ChatForest](https://chatforest.com/builders-log/claude-code-github-action-prompt-injection-supply-chain-security-builder-guide/)
46. [Anthropic AI coding assistant could be tricked into revealing secrets, Microsoft warns](https://cybernews.com/ai-news/anthropic-ai-coding-assistant-secrets-microsoft/)
47. [Microsoft Warns Claude Code GitHub Action May Expose CI/CD Secrets](https://gbhackers.com/microsoft-warns-claude-code-github/)
48. [Microsoft Threat Intelligence Exposes Prompt Injection Flaw In Anthropic Claude Code Action - The420.in](https://the420.in/microsoft-claudecode-vulnerability-github-secrets/)
49. [One GitHub issue reached CI secrets on three coding agents](https://ccleaks.com/news/black-hat-ci-agents-claude-code-gemini-codex-aug-2026)
50. [CVE-2026-54316 - GitHub Advisory Database](https://github.com/advisories/GHSA-fg94-h982-f3mm)
51. [Three AI Coding Agents, One GitHub Issue: CI/CD Secrets Exposed](https://labs.cloudsecurityalliance.org/research/csa-research-note-ai-coding-agent-cicd-secrets-20260808-csa/)
52. [RAXE-2026-051: Anthropic Claude Code CLI and Agent SDK OS Command Injection (CVE-2026-35022)](https://raxe.ai/labs/advisories/RAXE-2026-051)
53. [Claude Code CVE Database](https://cc.bruniaux.com/security/cves/)
54. [OSV - Open Source Vulnerabilities](https://osv.dev/vulnerability/CVE-2026-35022)
55. [Run Claude Code on a VPS in a Sandboxed Dev Container](https://milanjovanovic.tech/blog/claude-code-sandbox-vps)
