# LyraTestAgent API Adapter

This package is the persistent human-in-the-loop adapter used by FastAPI. Domain planning, retrieval, generation, guards, Unreal execution, and repair remain in `LyraTestAgent/`.

It provides TestSpec and patch review checkpoints, SQLite task persistence and restart recovery, isolated Git-worktree execution, strict build/discovery/run gates, deterministic repair loops, and catalog promotion only after a real passing execution.
