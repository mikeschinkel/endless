## Template vs. user-defined type: copy vs. reference (Mike, 2026-12-04, from E-2436)

- A template is copied into each task it creates. Fourteen go-pkgs adoption tasks would hold fourteen near-identical copies of the same instructions in the database.
- A user-defined task type is named and referenced. Its content is looked up, or generated on demand, from the type, so tasks of that type share one copy.
- Referencing needs the type to be versioned, so a task records which version of its type it was made from. Mike's current view: a revision number that only goes up is enough. SemVer is not needed. The versions could be kept in Git or tracked in the database. That is still open.
- E-2436 (where cross-project work lives) relies on this. An orchestrating task that fans out one homogeneous change to N member projects writes its children's plans from one source. With a referenced type, the N children point at that source instead of copying it.
