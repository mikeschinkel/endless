package verify

import (
	"encoding/base64"
	"strings"
	"unicode/utf16"
)

// Shell names the shell a target runs a suite's commands in (E-2756). Its value
// is also the key a suite writes a command under: a check's `sh` or
// `powershell`, and the same keys in a `setup` or `teardown` table. Naming the
// key after the shell is what lets a later shell (cmd, bash) be one more key in
// the same places rather than a new prefixed key per place.
type Shell string

const (
	// ShellSh is a POSIX shell: the local machine, and any remote host with
	// `sh`. Commands run as `sh -c <cmd>` locally and are fed to `sh -s`
	// remotely.
	ShellSh Shell = "sh"

	// ShellPowerShell is Windows PowerShell (powershell.exe, 5.1), which every
	// Windows host has. A script reaches it as `-EncodedCommand`, so it arrives
	// byte-for-byte whatever the host's SSH default shell is.
	ShellPowerShell Shell = "powershell"
)

// knownShells is every shell a suite may write a form for, in the order errors
// list them.
var knownShells = []Shell{ShellSh, ShellPowerShell}

// Valid reports whether s is a shell this build knows.
func (s Shell) Valid() (valid bool) {
	switch s {
	case ShellSh, ShellPowerShell:
		valid = true
	}
	return valid
}

// shellList renders the known shells for error metadata.
func shellList() (list string) {
	var parts []string

	parts = make([]string, len(knownShells))
	for i, s := range knownShells {
		parts[i] = string(s)
	}
	list = strings.Join(parts, ", ")
	return list
}

// Quote renders one argument as a literal word in s, so a command built from
// an argv passes each argument through unchanged.
func (s Shell) Quote(arg string) (quoted string) {
	switch s {
	case ShellPowerShell:
		// Inside single quotes PowerShell expands nothing; a literal quote is
		// doubled.
		quoted = "'" + strings.ReplaceAll(arg, "'", "''") + "'"
	default:
		// Inside single quotes sh expands nothing; a literal quote closes the
		// string, adds an escaped quote, and reopens it.
		quoted = "'" + strings.ReplaceAll(arg, "'", `'\''`) + "'"
	}
	return quoted
}

// Command renders an argv as one command line in s. PowerShell needs the call
// operator to run a command whose name is a quoted string.
func (s Shell) Command(argv []string) (cmd string) {
	var parts []string

	parts = make([]string, len(argv))
	for i, a := range argv {
		parts[i] = s.Quote(a)
	}
	cmd = strings.Join(parts, " ")
	if s == ShellPowerShell {
		cmd = "& " + cmd
	}
	return cmd
}

// EncodePowerShell encodes a script the way `powershell -EncodedCommand`
// expects it: UTF-16LE, then base64.
func EncodePowerShell(script string) (encoded string) {
	var units []uint16
	var raw []byte

	units = utf16.Encode([]rune(script))
	raw = make([]byte, 2*len(units))
	for i, u := range units {
		raw[2*i] = byte(u)
		raw[2*i+1] = byte(u >> 8)
	}
	encoded = base64.StdEncoding.EncodeToString(raw)
	return encoded
}
