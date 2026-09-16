#include "AutomationPlatformGauntletController.h"

#include "Async/Async.h"
#include "Engine/World.h"
#include "Misc/CommandLine.h"
#include "ProfilingDebugging/CsvProfiler.h"
#include "TimerManager.h"

void UAutomationPlatformGauntletController::OnPostMapChange(UWorld* World)
{
	FParse::Value(FCommandLine::Get(), TEXT("AutomationPlatformWarmupSeconds="), WarmupSeconds);
	FParse::Value(FCommandLine::Get(), TEXT("AutomationPlatformProfileSeconds="), ProfileSeconds);

	WarmupSeconds = FMath::Max(0.0f, WarmupSeconds);
	ProfileSeconds = FMath::Max(1.0f, ProfileSeconds);

	UE_LOG(LogGauntlet, Display, TEXT("AutomationPlatformGauntletController started. Warmup=%.2fs Profile=%.2fs"), WarmupSeconds, ProfileSeconds);

	FTimerHandle Timer;
	GetWorld()->GetTimerManager().SetTimer(Timer, this, &UAutomationPlatformGauntletController::StartTesting, WarmupSeconds, false);
}

void UAutomationPlatformGauntletController::StartTesting()
{
	StartProfiling();
}

void UAutomationPlatformGauntletController::StartProfiling()
{
	UE_LOG(LogGauntlet, Display, TEXT("Automation platform CSV profiling started"));
	FCsvProfiler::Get()->BeginCapture();

	FTimerHandle Timer;
	GetWorld()->GetTimerManager().SetTimer(Timer, this, &UAutomationPlatformGauntletController::StopProfiling, ProfileSeconds, false);
}

void UAutomationPlatformGauntletController::StopProfiling()
{
	UE_LOG(LogGauntlet, Display, TEXT("Automation platform CSV profiling stopping"));
	TSharedFuture<FString> Future = FCsvProfiler::Get()->EndCapture();

	AsyncTask(ENamedThreads::AnyThread, [this, Future]()
	{
		while (!Future.IsReady())
		{
			FPlatformProcess::SleepNoStats(0.01f);
		}

		AsyncTask(ENamedThreads::GameThread, [this]()
		{
			StopTesting();
		});
	});
}

void UAutomationPlatformGauntletController::OnTick(float DeltaTime)
{
}

void UAutomationPlatformGauntletController::StopTesting()
{
	UE_LOG(LogGauntlet, Display, TEXT("AutomationPlatformGauntletController stopped"));
	EndTest(0);
}
