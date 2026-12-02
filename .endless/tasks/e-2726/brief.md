Objective: low-friction onboarding for users with no YubiKey and no wish to manage App keys or PATs. Read E-2698's outcome.
- The Endless project registers one public GitHub App (Mike does this; an agent cannot) with only the permissions publishing needs, and device flow enabled. Users install it on chosen repos.
- Per release, Endless runs device flow: opens github.com/login/device in the system browser (not a webview; RFC 8252) and copies the code to the clipboard. The user token lives only in the Endless process's memory and is revoked when the command ends, so no 8-hour window exists. Caching across commands is opt-in and only behind a presence-gated store.
- endless secrets setup github walks the user through installing the app and writing the user-scope profile; Claude may explain but the user acts.
- Endless still works with no credential configured; publishing commands then say how to set one up.
Depends on the broker core sibling.