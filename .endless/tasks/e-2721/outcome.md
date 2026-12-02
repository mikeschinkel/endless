# E-2721 findings: can ssh-agent gate Endless secrets?

**Verdict: yes, with one sharp limit.** A cgo-free Go client using `golang.org/x/crypto/ssh/agent` can do both jobs: sign a GitHub App JWT, and derive a key-encryption key (KEK). Each use can be gated by a human, either a confirm prompt or a YubiKey touch. The limit: Endless cannot ask the agent whether a key is gated. Only a YubiKey PIV attestation proves it.

The prototype was a throwaway, built with `CGO_ENABLED=0`. Its only dependency is x/crypto v0.59.0, plus the standard library (crypto/rsa, crypto/hkdf, crypto/x509). It ran on macOS (Darwin 25.6) against Apple's OpenSSH 10.3p1 agent, Homebrew OpenSSH 10.6p2 (for sk keys only), and a YubiKey 5 Nano on firmware 5.2.4. Every test used a private agent on its own socket, never the user's launchd agent. Nothing from the prototype is committed.

## Q1. RS256 signing: YES, proven offline and online

- The client sends `SignWithFlags(key, signingInput, SignatureFlagRsaSha256)`. The agent returns format `rsa-sha2-256`, and the blob is a raw PKCS#1 v1.5 SHA-256 signature, which is exactly the JWS RS256 signature. `rsa.VerifyPKCS1v15(pub, SHA256, sha256(input), blob)` returns OK, and `openssl dgst -sha256 -verify` independently prints "Verified OK".
- **Online test.** The private key of a throwaway GitHub App (App ID 6022228, PKCS#1 PEM, RSA-2048) went into a private agent. A JWT (`iss`=App ID, `iat`=now−60, `exp`=now+540) was signed through the agent.
  - `GET /app` with that JWT returned the app.
  - `POST /app/installations/{id}/access_tokens` returned a `ghs_` installation token.
  - Revoking it with `DELETE /installation/token` returned 204, and reusing it afterwards returned 401.
- **The same works on a YubiKey.** A touch-always RSA-2048 key in PIV slot 95, loaded with `ssh-add -s libykcs11`, produced an `rsa-sha2-256` signature that verifies as RS256.
- **Gotcha.** Without the flag, an RSA key signs `ssh-rsa`, which is SHA-1. The client must always set `SignatureFlagRsaSha256`. Bitwarden's agent goes further and refuses an RSA sign request that carries no flag.

## Q2. Key derivation from signatures: RSA and ed25519 YES; ECDSA and sk-* NO

Method: sign the fixed challenge `"endless-kek-v1:" + key fingerprint` N times, compare the signatures, run HKDF-SHA256 on one to get a 32-byte KEK, then AES-GCM-encrypt with a KEK from one signature and decrypt with a KEK from a later one.

| Key | Deterministic | KEK round trip |
|---|---|---|
| RSA-3072 (file key) | yes, 3 of 3 identical | OK |
| ed25519 (file key) | yes, 3 of 3 identical | OK |
| RSA-2048 in YubiKey PIV, touch=always | yes, 3 of 3 identical | OK |
| ECDSA P-256 | **no** (lengths 72/74/74) | n/a |
| sk-ssh-ed25519 (FIDO, YubiKey) | **no** | n/a |

- **ECDSA** uses a random nonce, so no two signatures match.
- **sk keys** return 5 extra bytes with each signature: 1 flag byte and a 4-byte counter. The authenticator signs over that counter, so every signature differs.
- sk keys can still gate *signing*, but they can never serve as a KEK.
- sk keys also cannot produce an RS256 JWT, because they are ed25519 or ECDSA only.

**Design consequence.** The KEK is the signature itself, run through HKDF. It is a static secret that a human gates each time it is *recomputed*, and that is all. Any process that obtains one approved signature over the challenge holds the KEK for good. It needs no further approval to decrypt any file encrypted under that KEK. Contrast the JWT: a stolen signed JWT expires in at most 10 minutes, and a stolen installation token in 1 hour. The gate therefore protects each *decryption event*, not the secret at rest against a process that has already won one approval. Two mitigations follow:
- Keep a plaintext secret, and the KEK, only in the memory of the Endless process for one command.
- Prefer signing over storing wherever the provider allows it. A GitHub App key held in the agent, minting a short-lived token per command, beats an encrypted PAT unlocked by the KEK.

## Q3. Presence gating: confirm YES, PIV touch YES, sk touch YES; password managers YES per docs

- **`ssh-add -c` with Apple's ssh-agent: prompts on every signature.**
  - With an instrumented `SSH_ASKPASS`, 3 signatures produced 3 calls of "Allow use of key proto-ed25519? Key fingerprint SHA256:…".
  - A denial (askpass exit 1) refused the signature: `agent: failed to sign challenge`.
  - **macOS ships no askpass program.** With none configured, a confirm-gated key fails closed. Every signature is refused, with no prompt.
  - So a user who wants this gate must install an askpass, for example `brew install theseal/ssh-askpass/ssh-askpass`, and set `SSH_ASKPASS` and `SSH_ASKPASS_REQUIRE` in the agent's own environment via launchctl.
  - **The prompt names only the key.** It shows neither the requesting process nor what the signature is for. A user can't tell Endless's request from an agent's or anything else's.
- **YubiKey PIV with touch=always, through PKCS#11: requires a touch on every signature.**
  - Four spoken prompts, four touches, four signatures, each taking 2.2–2.9s.
  - With no touch, the signature failed after about 14s (`C_Sign failed: 257`, then the agent refused).
  - Three findings about the PKCS#11 route:
    1. `ssh-agent` refuses providers outside its `-P` allowlist, which defaults to `/usr/lib*/*,/usr/local/lib*/*`. Homebrew's `/opt/homebrew/lib/libykcs11.dylib` is refused with "agent refused operation". The user's launchd agent would need to be started with `-P` widened, or the library would have to live in an allowed path.
    2. OpenSSH requires the PIV PIN once at `ssh-add -s` time ("pin required"), even for a key whose PIN policy is never. After that, signing needs only a touch.
    3. ykcs11 exposes only slots that hold a certificate, so the slot needs one. A certificate signed by any CA works, and importing it needs only the management key.
- **FIDO sk keys: require a touch per signature** (1.9–3.4s, 3 of 3).
  - Apple's OpenSSH can't create them at all ("No FIDO SecurityKeyProvider specified"). That takes Homebrew OpenSSH, which brings libfido2.
  - Enrollment asks for the FIDO2 PIN when the authenticator has one set.
- **1Password SSH agent:** yes, per its docs (not tested here; it isn't installed).
  - The "Per key, per request" setting asks on every request. The default is per key, per application.
  - The prompt names the requesting process. Touch ID or Apple Watch can approve.
  - It can import RSA PEMs (PKCS#1 and PKCS#8, 2048/3072/4096 bits), so a GitHub App key can be stored there.
  - Source: https://www.1password.dev/ssh/agent/security/ and /ssh/manage-keys/
- **Bitwarden SSH agent:** yes, per its source (not tested here).
  - The `SshAgentPromptType.Always` setting prompts on every sign. The help pages document only "Never" and "Remember until vault is locked".
  - "Remember" caches per key, *not* per process, so one approval covers every local process until the vault locks.
  - The dialog shows the process name when it can get one.
  - It refuses RSA without the SHA-2 flags and signs arbitrary data.
  - Import accepts OpenSSH or PKCS#8 only, so a GitHub App's PKCS#1 key would need converting first.
  - Source: https://bitwarden.com/help/ssh-agent/ and bitwarden/clients `apps/desktop/desktop_native/ssh_agent/`
- **Nothing found restricts the payload.** None of the agents limits what data a client may sign, so signing a JWT signing input or a KDF challenge is unrestricted.

## Q4. Verifiability: from the agent, NO. Through PIV attestation, YES (but not via ssh-agent)

- **The agent protocol carries no constraint data.** `REQUEST_IDENTITIES` returns only blob and comment. A plain key, a key added with `-c` and a key added with `-t 600` were indistinguishable in the list. OpenSSH's `query` extension returns only `session-bind@openssh.com`, and Bitwarden handles no other extension. 1Password documents none.
- **Timing is not evidence either.** A confirm prompt or a touch makes a signature slow, but a slow signature proves nothing, and a scripted askpass answers in milliseconds.
- **YubiKey PIV attestation does prove the touch policy, verified here in pure Go:**
  - `ykman piv keys attest 95` produces a leaf certificate signed by the device's F9 attestation certificate, and F9 is signed by Yubico's PIV root CA (`piv-attestation-ca.pem`). Both signatures verify with crypto/x509.
  - Extension `1.3.6.1.4.1.41482.3.8` holds `01 02`, meaning PIN policy never and touch policy always.
  - Extension `.3.7` holds the device serial (11060241), which matches the key.
  - The attested public key is byte-identical to the slot's public key, which is the key the agent lists, so Endless can bind "agent key X" to "touch-always key on YubiKey serial S".
  - **Gotcha:** on firmware 5.2.4 the F9 certificate lacks the CA basic constraint, so `x509.Certificate.Verify` rejects the chain with "parent certificate cannot sign this kind of certificate". Verify with `CheckSignature` on each link instead.
- **Fetching the attestation is not an agent operation.** It needs PC/SC access to the card, either through go-piv (cgo on macOS and Linux) or by running `ykman` or `yubico-piv-tool`. It is a one-time enrollment step, not something done on each use. Endless can store the verified attestation with the key's fingerprint and later just check that the agent offers that fingerprint.
- **Attestation covers only keys generated on the device.** A GitHub App private key comes from GitHub, so importing it into PIV (`ykman piv keys import --touch-policy always`) gives touch-gated signing but no attestation.
- **Neither the confirm gate nor the password-manager gates can be verified.** Endless has to trust the user's configuration for those.

## What this means for E-2698's backend tiers

1. **ssh-agent can be a flagship backend, and it stays cgo-free.** One pure-Go client covers Apple's ssh-agent (with `-c`), 1Password, Bitwarden and the YubiKey PIV tier through PKCS#11, with no go-piv, purego or helper binary on the signing path. Choose the key by fingerprint from config, and always send the SHA-256 flag for RSA.
2. **Two uses, two key families.**
   - **Provider credentials that can be signing keys, such as a GitHub App:** keep the RSA key itself in the agent and mint a short-lived token per command. This is the strongest shape, because nothing long-lived ever leaves the gate.
   - **Static secrets, such as a PAT or an npm token:** encrypt them under an HKDF KEK from an RSA or ed25519 signature. This needs a deterministic key, so never ECDSA or sk. Accept that one approved signature equals the KEK.
3. **Presence tiers, strongest first:**
   1. PIV touch=always, which is attestable.
   2. sk touch, which gates signing only and can't be a KEK.
   3. 1Password or Bitwarden per-request approval, whose prompt names the process.
   4. `ssh-add -c`, which needs a user-installed askpass and shows no caller identity.
   5. An ungated agent key, which is no better than a file key.
4. **Where cgo or a helper still matters:** only the optional one-time attestation check. Running `ykman` is enough for a prototype. go-piv with cgo, or a small helper, would be needed only if Endless must verify attestation without ykman installed.
5. **Setup friction Endless must document or automate (PRODUCT):**
   - Apple's agent needs `-P` widened for Homebrew's libykcs11.
   - It needs the PIV PIN once per `ssh-add -s`.
   - `ssh-add -c` needs an askpass installed and wired into the agent's environment.
   - sk keys need Homebrew OpenSSH.
   - Bitwarden needs PKCS#8 keys.

## Side effects on this machine (all reverted or noted)

- **Throwaway keys briefly in the user's real agent.** A socket-path-too-long failure sent three throwaway keys (`proto-rsa`, `proto-ed25519`, `proto-ecdsa`) into the user's launchd agent, and the prototype signed one KDF challenge with the user's own ed25519 key. All three were removed immediately (`ssh-add -d`), and the agent holds only the user's key again. Later runs go through `withagent.sh`, which aborts unless the private agent actually started.
- **YubiKey PIV reset.** The user ran `ykman piv reset`, clearing an expired (2023) HPE certificate that HPE's own tools had enrolled. FIDO2, OATH, OTP and OpenPGP were untouched. A throwaway RSA key and certificate now sit in **retired slot 95**, and PIN, PUK and management key are at **factory defaults**. To clean up:
  - Run `ykman piv reset` again (firmware 5.2.4 can't delete a single key).
  - Then set your own PIN, PUK and management key.
- **HPE CA removed.** The "Hewlett Packard Enterprise Collaboration CA G21" certificate was deleted from the login keychain, at the user's request.
- **FIDO2 PIN entry failed.** Two empty PIN attempts failed during an sk enrollment that ran with no terminal. The retry counter still reads 8 of 8.
- **The throwaway GitHub App** (ID 6022228, installation 188181296) still exists, and its private key is still in `~/Downloads`. The installation token was revoked. To clean up, delete the app and the `.pem`.
- **Homebrew installs:** `yubico-piv-tool` and `openssh` (the user installed both).
