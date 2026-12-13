#pragma once

#include "Containers/Ticker.h"
#include "CoreMinimal.h"

class UGameInstance;
class ULyraTestAgentNativeBotComponent;

struct FLyraTestAgentLoadBotConfig
{
    int32 RandomSeed = 1001;
    float ReadyTimeoutSeconds = 30.f;
    float TargetRefreshSeconds = 0.5f;
    float PreferredCombatDistance = 1400.f;
    float MaximumFireDistance = 5000.f;
    float AimToleranceDegrees = 8.f;
    float FireIntervalSeconds = 0.35f;
    float FireHoldSeconds = 0.1f;
    float TargetStickinessSeconds = 2.0f;
    float StrafeChangeSeconds = 1.25f;
    float DamageObservationSeconds = 2.5f;
};

/** Bridge lifetime adapter. Combat decisions come from Lyra's native behavior tree. */
class FLyraTestAgentLoadBotController
{
public:
    using FEventSink = TFunction<void(const FString&, const FString&, int32)>;
    FLyraTestAgentLoadBotController(UGameInstance* InGameInstance, FEventSink InEventSink);
    ~FLyraTestAgentLoadBotController();
    void Start(const FLyraTestAgentLoadBotConfig& InConfig);
    void Stop(bool bEmitEvent = true);
    bool IsRunning() const { return TickerHandle.IsValid(); }
private:
    bool Tick(float DeltaSeconds);
    TWeakObjectPtr<UGameInstance> GameInstance;
    TWeakObjectPtr<ULyraTestAgentNativeBotComponent> Component;
    FEventSink EventSink;
    FLyraTestAgentLoadBotConfig Config;
    double StartedAt = 0;
    FTSTicker::FDelegateHandle TickerHandle;
};
