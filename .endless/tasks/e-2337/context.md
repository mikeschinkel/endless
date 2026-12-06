The ordering graph under `session status` (internal/sessionstatuscmd/graph.go,
data from `SessionGraphData` in internal/monitor/session_graph.go) drops a
`precedes` link as soon as the earlier task is spawned. It should keep showing
the link until that task lands.

How it happens today:
- `graphSeeds` excludes every row that is in flight (a live session is on it),
  so a task stops seeding the graph the moment it is spawned.
- `SessionGraphData` then adds back non-terminal tasks that point at a seed,
  but its recursive walk follows only `dep_type = 'blocks'`. A `precedes`
  source is never added back, so the edge and the spawned task disappear
  from the graph.

A `blocks` link survives the same transition because of that walk, which is
the behaviour the user expects from both.

Seen on 2026-10-14: four tasks were linked
E-2333 -> E-2332 -> E-2334 -> E-2331 with `precedes`. Spawning E-2333 removed
it from the graph at once, although it had not landed.

What the user asked for:
- In the graph, a spawned task's id stays bright until the task lands.
- In the task table, that task's row stays dimmed, as it is today.

Today the renderer dims every in-flight id in the graph (`lineSegments`, via
`GraphNode.InFlight`). That dimming has to stop for spawned tasks, while the
row's dimming in the table is left as is.



**Same cause for conflicts_with (2026-12-06).** Since this was filed, `SessionGraphData`'s walk follows precedes as well as blocks, but it still never follows `conflicts_with`. A conflicts_with edge is drawn only when both ends are already nodes. So an in-flight task, which `graphSeeds` excludes, vanishes from the graph along with its `<>` edges, even though it conflicts until it lands. Seen in E-2799's session: E-2222 was spawned and linked conflicts_with to E-2801 and E-2802; the graph showed `E-2802 <> E-2804` but nothing involving E-2222. Mike: it should still be in the graph, because until it lands it would conflict. The fix covers all three relation kinds alike: an open, unlanded task related to a seed stays a node until it lands.
