Make endless task update atomic with respect to --items-file: when the call is refused for any field, no plan items are written, so the refusal's 'Nothing was changed' is true. Success: a refused task update leaves the task's items exactly as they were, and a re-run of the corrected command does not depend on whether the items file carries ids.

Also make --description-file (and any other one-line field loaded from a file) accept a file that ends in one trailing newline, as editors write it; an embedded newline is still refused.
