Objective: prove or disprove, with a throwaway prototype that is not shipped, that Endless can use ssh-agent (golang.org/x/crypto/ssh/agent, pure Go, no cgo) as its presence-gated secrets primitive.

Questions to answer:
1. RS256 signing. Does an ssh-agent RSA signature with the SHA-256 flag over a JWT signing input verify as RS256 (crypto/rsa VerifyPKCS1v15, SHA-256)? Prove offline first. If the user offers a throwaway GitHub App, also exchange the JWT for an installation token.
2. Key derivation. Are signatures deterministic enough to work as a key-encryption key (sign a fixed challenge, then HKDF)? RSA PKCS#1 v1.5 and ed25519 should be; sk-* FIDO keys (counter) and ECDSA should not. Confirm each.
3. Presence. Does ssh-add -c prompt on every signature on macOS? Does a YubiKey PIV key added through a PKCS#11 provider (ssh-add -s with libykcs11 or OpenSC) with touch policy 'always' require a touch on every signature? Do the 1Password and Bitwarden SSH agents ask for approval on each use?
4. Verifiability. Can Endless tell whether a key in the agent is confirmation- or touch-gated? If not, can a PIV attestation certificate (YubiKey) prove the touch policy?

Success: a yes/no per question with the evidence, plus what it means for the backend tiers in E-2698's synthesis (ssh-agent as a flagship backend versus go-piv with cgo, purego or a separate helper binary). Scope: local machine only.