The exemption makes two tests: that the directory's whole listing is the
runner's config file, and that the file's content is the tmux socket directory
the runner writes. The second test is the one that carries the proof — no
other writer produces that content — and it stands on its own.

Dropping the listing test and keeping the content test leaves the exemption
reading only the file it is about, so what else the run wrote beside it stops
mattering.

The guard must stay no weaker than it is: the exemption still has to fail for
a config directory the runner did not write, including one whose config file
merely mentions a socket directory. The content test is anchored at both ends
for that reason, and stays anchored.

Keeping it in step with the runner's own config writer is already a documented
obligation of this function, and remains one.
