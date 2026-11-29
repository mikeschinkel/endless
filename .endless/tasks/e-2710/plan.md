`taskrow.TypeLetter` maps type slugs to the one-letter type column in `session status` and `session monitor`. It has no `plan` case, so plan tasks fall through to the default `T`.

Move the letter onto the `tasktype` enum: add `Letter()` returning T, F, R, E, B and P. Have `taskrow.TypeLetter` parse the slug and return `Letter()`, keeping `T` for an empty or unknown slug, as today. A test over `tasktype.All()` requires every type to have a non-empty letter, distinct from every other type's, so a future type cannot fall back to `T` silently.
