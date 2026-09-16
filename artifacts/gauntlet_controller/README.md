# Automation Platform Gauntlet Controller

This package is a fixed Gauntlet lifecycle controller for all platform performance cases.

## Files

- `AutomationPlatformGauntletController.h`
- `AutomationPlatformGauntletController.cpp`
- `AutomationPlatformPerformanceTest.cs`

## Unreal project setup

1. Copy the C++ controller into the Lyra game module, for example:
   `Source/LyraGame/Tests/Gauntlet/AutomationPlatformGauntletController.*`
2. Add `Gauntlet` to `LyraGame.Build.cs` private dependencies if it is not already present.
3. Add the C# test to an engine AutomationScripts project.
4. Run Gauntlet with:

```text
RunUAT RunUnreal -project=<LyraStarterGame.uproject> -platform=Android -configuration=Development -test=AutomationPlatformPerformanceTest -build=staged -uploaddir=<report-dir> -ProfileSeconds=15
```

## Runtime knobs

- `-ProfileSeconds=<seconds>` is read by the C# test and forwarded to the client.
- `-AutomationPlatformProfileSeconds=<seconds>` is read by the C++ controller inside the game.
- `-AutomationPlatformWarmupSeconds=<seconds>` can override the default 3 second warmup.

The platform defaults to CSV Profiler. On Android, report parsing prefers `FrameTime_StatUnit` over `FrameTime` because it is based on Tick delta time and is more stable in frame-capped scenarios.
